using System;
using System.Linq;
using NLog;

namespace NzbDrone.Core.Books
{
    public interface ICheckIfAuthorShouldBeRefreshed
    {
        bool ShouldRefresh(Author author);
    }

    public class ShouldRefreshAuthor : ICheckIfAuthorShouldBeRefreshed
    {
        private readonly IBookService _bookService;
        private readonly Logger _logger;

        public ShouldRefreshAuthor(IBookService bookService, Logger logger)
        {
            _bookService = bookService;
            _logger = logger;
        }

        public bool ShouldRefresh(Author author)
        {
            if (!author.LastInfoSync.HasValue)
            {
                _logger.Trace("Author {0} has never been refreshed, should refresh.", author.Name);
                return true;
            }

            if (author.LastInfoSync < DateTime.UtcNow.AddDays(-30))
            {
                _logger.Trace("Author {0} last updated more than 30 days ago, should refresh.", author.Name);
                return true;
            }

            if (author.LastInfoSync >= DateTime.UtcNow.AddHours(-12))
            {
                _logger.Trace("Author {0} last updated less than 12 hours ago, should not be refreshed.", author.Name);
                return false;
            }

            var lastBook = _bookService.GetBooksByAuthor(author.Id).MaxBy(e => e.ReleaseDate);

            // Every author counts as continuing unless known dead, as Goodreads doesn't say
            // whether one has stopped writing: a weekly refresh, and none for an author without
            // a book in 25 years, keep the library from flooding Goodreads with requests
            var active = lastBook?.ReleaseDate == null || lastBook.ReleaseDate > DateTime.UtcNow.AddYears(-25);

            if (author.Metadata.Value.Status == AuthorStatusType.Continuing && active && author.LastInfoSync < DateTime.UtcNow.AddDays(-7))
            {
                _logger.Trace("Author {0} is continuing and has not been refreshed in 7 days, should refresh.", author.Name);
                return true;
            }

            if (lastBook != null && lastBook.ReleaseDate > DateTime.UtcNow.AddDays(-30))
            {
                _logger.Trace("Last book in {0} released less than 30 days ago, should refresh.", author.Name);
                return true;
            }

            _logger.Trace("Author {0} ended long ago, should not be refreshed.", author.Name);
            return false;
        }
    }
}
