using System;
using System.Collections.Generic;
using System.Linq;
using FluentValidation;
using FluentValidation.Results;
using NLog;
using NzbDrone.Core.Exceptions;
using NzbDrone.Core.ImportLists.Exclusions;
using NzbDrone.Core.MetadataSource;
using NzbDrone.Core.RootFolders;

namespace NzbDrone.Core.Books
{
    public interface IAddBookService
    {
        Book AddBook(Book book, bool doRefresh = true);
        List<Book> AddBooks(List<Book> books, bool doRefresh = true);
    }

    public class AddBookService : IAddBookService
    {
        private readonly IAuthorService _authorService;
        private readonly IAddAuthorService _addAuthorService;
        private readonly IBookService _bookService;
        private readonly IProvideBookInfo _bookInfo;
        private readonly IImportListExclusionService _importListExclusionService;
        private readonly IRootFolderService _rootFolderService;
        private readonly Logger _logger;

        public AddBookService(IAuthorService authorService,
                               IAddAuthorService addAuthorService,
                               IBookService bookService,
                               IProvideBookInfo bookInfo,
                               IImportListExclusionService importListExclusionService,
                               IRootFolderService rootFolderService,
                               Logger logger)
        {
            _authorService = authorService;
            _addAuthorService = addAuthorService;
            _bookService = bookService;
            _bookInfo = bookInfo;
            _importListExclusionService = importListExclusionService;
            _rootFolderService = rootFolderService;
            _logger = logger;
        }

        public Book AddBook(Book book, bool doRefresh = true)
        {
            _logger.Debug($"Adding book {book}");

            book = AddSkyhookData(book);

            // we allow adding extra editions, so check if the book already exists
            var dbBook = _bookService.FindById(book.ForeignBookId);
            if (dbBook != null)
            {
                book.UseDbFieldsFrom(dbBook);
            }

            // Remove any import list exclusions preventing addition
            _importListExclusionService.Delete(book.ForeignBookId);
            _importListExclusionService.Delete(book.AuthorMetadata.Value.ForeignAuthorId);

            // Note it's a manual addition so it's not deleted on next refresh
            book.AddOptions.AddType = BookAddType.Manual;
            book.Editions.Value.Single(x => x.Monitored).ManualAdd = true;

            // Add the author if necessary
            var dbAuthor = _authorService.FindById(book.AuthorMetadata.Value.ForeignAuthorId);
            if (dbAuthor == null)
            {
                var requested = book.Author.Value;
                var author = requested;

                // The metadata can file the book under a co-author of the author it was asked for
                // with. Add that author alongside the requested one rather than renaming it, which
                // an import list has already added, monitoring only this book: nobody asked for
                // the rest of theirs.
                if (requested.Id != 0 || requested.Metadata.Value?.ForeignAuthorId != book.AuthorMetadata.Value.ForeignAuthorId)
                {
                    var options = new AddAuthorOptions
                    {
                        Monitor = MonitorTypes.None,
                        Monitored = requested.Monitored,
                        SearchForMissingBooks = false
                    };

                    if (book.Monitored)
                    {
                        options.BooksToMonitor.Add(book.ForeignBookId);
                    }

                    author = new Author
                    {
                        Metadata = book.AuthorMetadata.Value,
                        Monitored = requested.Monitored,
                        MonitorNewItems = NewItemMonitorTypes.None,
                        QualityProfileId = requested.QualityProfileId,
                        MetadataProfileId = requested.MetadataProfileId,

                        // An author from the library has a Path, not a RootFolderPath
                        RootFolderPath = requested.RootFolderPath ?? _rootFolderService.GetBestRootFolderPath(requested.Path),
                        Tags = requested.Tags,
                        AddOptions = options
                    };
                }

                dbAuthor = _addAuthorService.AddAuthor(author, false);
            }

            book.Author = dbAuthor;
            book.AuthorMetadataId = dbAuthor.AuthorMetadataId;
            _bookService.AddBook(book, doRefresh);

            return book;
        }

        public List<Book> AddBooks(List<Book> books, bool doRefresh = true)
        {
            var added = DateTime.UtcNow;
            var addedBooks = new List<Book>();

            foreach (var a in books)
            {
                a.Added = added;
                try
                {
                    addedBooks.Add(AddBook(a, doRefresh));
                }
                catch (Exception ex)
                {
                    // Could be a bad id from an import list
                    _logger.Error(ex, "Failed to import id: {0} - {1}", a.ForeignBookId, a.Title);
                }
            }

            return addedBooks;
        }

        private Book AddSkyhookData(Book newBook)
        {
            // An import list item can name only the work, and then has no edition
            var editionId = newBook.Editions.Value.SingleOrDefault(x => x.Monitored)?.ForeignEditionId;

            Tuple<string, Book, List<AuthorMetadata>> tuple = null;
            try
            {
                tuple = _bookInfo.GetBookInfo(newBook.ForeignBookId, editionId);
            }
            catch (BookNotFoundException)
            {
                _logger.Error("Book with Foreign Id {0} was not found, it may have been removed from Goodreads.", newBook.ForeignBookId);

                throw new ValidationException(new List<ValidationFailure>
                                              {
                                                  new ValidationFailure("GoodreadsId", "A book with this ID was not found", newBook.ForeignBookId)
                                              });
            }

            newBook.UseMetadataFrom(tuple.Item2);
            newBook.Added = DateTime.UtcNow;

            newBook.Editions = tuple.Item2.Editions.Value;

            // Without a requested edition, the one the metadata monitors is kept. A requested
            // edition is never swapped for another, which could be in another language.
            if (editionId != null)
            {
                var requested = newBook.Editions.Value.SingleOrDefault(x => x.ForeignEditionId == editionId);

                if (requested == null)
                {
                    _logger.Error("Edition {0} is not one of the editions of book {1}", editionId, newBook.ForeignBookId);

                    throw new ValidationException(new List<ValidationFailure>
                                                  {
                                                      new ValidationFailure("ForeignEditionId", "This edition was not found among the book's editions", editionId)
                                                  });
                }

                newBook.Editions.Value.ForEach(x => x.Monitored = false);
                requested.Monitored = true;
            }

            var metadata = tuple.Item3.FirstOrDefault(x => x.ForeignAuthorId == tuple.Item1);
            newBook.AuthorMetadata = metadata;

            return newBook;
        }
    }
}
