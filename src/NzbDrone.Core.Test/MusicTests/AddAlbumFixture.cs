using System;
using System.Collections.Generic;
using System.Linq;
using FizzWare.NBuilder;
using FluentAssertions;
using FluentValidation;
using Moq;
using NUnit.Framework;
using NzbDrone.Core.Books;
using NzbDrone.Core.Exceptions;
using NzbDrone.Core.MetadataSource;
using NzbDrone.Core.Organizer;
using NzbDrone.Core.RootFolders;
using NzbDrone.Core.Test.Framework;
using NzbDrone.Test.Common;

namespace NzbDrone.Core.Test.MusicTests
{
    [TestFixture]
    public class AddBookFixture : CoreTest<AddBookService>
    {
        private Author _fakeAuthor;
        private Book _fakeBook;

        [SetUp]
        public void Setup()
        {
            _fakeAuthor = Builder<Author>
                .CreateNew()
                .With(s => s.Path = null)
                .With(s => s.Metadata = Builder<AuthorMetadata>.CreateNew().Build())
                .Build();
        }

        private void GivenValidBook(string bookId, string editionId)
        {
            _fakeBook = Builder<Book>
                .CreateNew()
                .With(x => x.Editions = Builder<Edition>
                      .CreateListOfSize(1)
                      .TheFirst(1)
                      .With(e => e.ForeignEditionId = editionId)
                      .With(e => e.Monitored = true)
                      .BuildList())
                .Build();

            Mocker.GetMock<IProvideBookInfo>()
                .Setup(s => s.GetBookInfo(bookId, It.IsAny<string>()))
                .Returns(Tuple.Create(_fakeAuthor.Metadata.Value.ForeignAuthorId,
                                      _fakeBook,
                                      new List<AuthorMetadata> { _fakeAuthor.Metadata.Value }));

            Mocker.GetMock<IAddAuthorService>()
                .Setup(s => s.AddAuthor(It.IsAny<Author>(), It.IsAny<bool>()))
                .Returns(_fakeAuthor);
        }

        private void GivenValidPath()
        {
            Mocker.GetMock<IBuildFileNames>()
                  .Setup(s => s.GetAuthorFolder(It.IsAny<Author>(), null))
                  .Returns<Author, NamingConfig>((c, n) => c.Name);
        }

        private Book BookToAdd(string editionId, string bookId, string authorId)
        {
            return new Book
            {
                ForeignBookId = bookId,
                Editions = new List<Edition>
                {
                    new Edition
                    {
                        ForeignEditionId = editionId,
                        Monitored = true
                    }
                },
                AuthorMetadata = new AuthorMetadata
                {
                    ForeignAuthorId = authorId
                }
            };
        }

        [Test]
        public void should_be_able_to_add_a_book_without_passing_in_name()
        {
            var newBook = BookToAdd("edition", "book", "author");

            GivenValidBook("book", "edition");
            GivenValidPath();

            var book = Subject.AddBook(newBook);

            book.Title.Should().Be(_fakeBook.Title);
        }

        [Test]
        public void should_ask_the_metadata_for_the_requested_edition()
        {
            var newBook = BookToAdd("edition", "book", "author");

            GivenValidBook("book", "edition");
            GivenValidPath();

            Subject.AddBook(newBook);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("book", "edition"), Times.Once());
        }

        [Test]
        public void should_not_add_another_edition_in_place_of_the_requested_one()
        {
            // An import list naming a translation must not get the most popular edition instead
            var newBook = BookToAdd("translation", "book", "author");

            GivenValidBook("book", "popular-edition");
            GivenValidPath();

            Assert.Throws<ValidationException>(() => Subject.AddBook(newBook));
            ExceptionVerification.ExpectedErrors(1);
        }

        [Test]
        public void should_monitor_the_metadata_choice_when_no_edition_is_requested()
        {
            // Import list items can name only the work
            var newBook = BookToAdd("edition", "book", "author");
            newBook.Editions = new List<Edition>();

            GivenValidBook("book", "popular-edition");
            GivenValidPath();

            var book = Subject.AddBook(newBook);

            book.Editions.Value.Should().ContainSingle(x => x.Monitored)
                .Which.ForeignEditionId.Should().Be("popular-edition");
            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("book", null), Times.Once());
        }

        [Test]
        public void should_add_the_author_the_metadata_files_the_book_under_without_renaming_the_requested_one()
        {
            // An import list names Gaiman, already added this sync; the metadata files Good Omens under Pratchett
            var newBook = BookToAdd("edition", "book", "1221698");
            var requested = new Author { Id = 7, QualityProfileId = 3, MetadataProfileId = 4, RootFolderPath = "/books", Metadata = new AuthorMetadata { ForeignAuthorId = "1221698", Name = "Neil Gaiman" } };
            newBook.Author = requested;

            GivenValidBook("book", "edition");
            GivenValidPath();

            Subject.AddBook(newBook);

            requested.Metadata.Value.ForeignAuthorId.Should().Be("1221698");
            Mocker.GetMock<IAddAuthorService>()
                .Verify(s => s.AddAuthor(It.Is<Author>(a => a != requested &&
                                                           a.Metadata.Value.ForeignAuthorId == _fakeAuthor.Metadata.Value.ForeignAuthorId &&
                                                           a.QualityProfileId == 3 &&
                                                           a.RootFolderPath == "/books"),
                                         false), Times.Once());
        }

        [Test]
        public void should_add_the_metadata_author_into_the_requested_ones_root_folder_when_that_one_is_in_the_library()
        {
            // An author loaded from the library has no RootFolderPath, only a Path
            var newBook = BookToAdd("edition", "book", "1221698");
            newBook.Author = new Author { Id = 7, Path = "/books/Neil Gaiman", Metadata = new AuthorMetadata { ForeignAuthorId = "1221698", Name = "Neil Gaiman" } };

            Mocker.GetMock<IRootFolderService>()
                .Setup(s => s.GetBestRootFolderPath("/books/Neil Gaiman"))
                .Returns("/books");

            GivenValidBook("book", "edition");
            GivenValidPath();

            Subject.AddBook(newBook);

            Mocker.GetMock<IAddAuthorService>()
                .Verify(s => s.AddAuthor(It.Is<Author>(a => a.RootFolderPath == "/books"), false), Times.Once());
        }

        [Test]
        public void should_monitor_only_the_requested_book_of_an_author_nobody_asked_for()
        {
            // An import list that monitors and searches its authors' whole bibliographies named Gaiman, not Pratchett
            var newBook = BookToAdd("edition", "book", "1221698");
            newBook.Monitored = true;
            newBook.Author = new Author
            {
                Id = 7,
                RootFolderPath = "/books",
                Monitored = true,
                MonitorNewItems = NewItemMonitorTypes.All,
                Metadata = new AuthorMetadata { ForeignAuthorId = "1221698", Name = "Neil Gaiman" },
                AddOptions = new AddAuthorOptions { Monitor = MonitorTypes.All, SearchForMissingBooks = true }
            };

            GivenValidBook("book", "edition");
            GivenValidPath();

            var added = Subject.AddBook(newBook);

            Mocker.GetMock<IAddAuthorService>()
                .Verify(s => s.AddAuthor(It.Is<Author>(a => a.MonitorNewItems == NewItemMonitorTypes.None &&
                                                           !a.AddOptions.SearchForMissingBooks &&
                                                           a.AddOptions.BooksToMonitor.SequenceEqual(new[] { added.ForeignBookId })),
                                         false), Times.Once());
        }

        [Test]
        public void should_throw_if_book_cannot_be_found()
        {
            var newBook = BookToAdd("edition", "book", "author");

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("book", It.IsAny<string>()))
                  .Throws(new BookNotFoundException("edition"));

            Assert.Throws<ValidationException>(() => Subject.AddBook(newBook));

            ExceptionVerification.ExpectedErrors(1);
        }
    }
}
