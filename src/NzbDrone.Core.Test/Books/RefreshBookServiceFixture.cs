using System;
using System.Collections.Generic;
using FluentAssertions;
using Moq;
using NUnit.Framework;
using NzbDrone.Core.Books;
using NzbDrone.Core.Books.Commands;
using NzbDrone.Core.Exceptions;
using NzbDrone.Core.MetadataSource;
using NzbDrone.Core.MetadataSource.BookInfo;
using NzbDrone.Core.Test.Framework;
using NzbDrone.Test.Common;

namespace NzbDrone.Core.Test.Books
{
    // A book can be removed from Goodreads after it was added; the metadata service then
    // answers 404 for its work id.
    [TestFixture]
    public class RefreshBookServiceFixture : CoreTest<RefreshBookService>
    {
        private Book _removed;
        private Book _present;

        [SetUp]
        public void SetUp()
        {
            _removed = new Book { Id = 1, ForeignBookId = "111", Title = "Removed", AuthorMetadataId = 5 };
            _present = new Book { Id = 2, ForeignBookId = "222", Title = "Present", AuthorMetadataId = 5 };

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("111"))
                  .Throws(new BookNotFoundException("111"));

            Mocker.GetMock<IBookService>()
                  .Setup(s => s.GetBooks(It.IsAny<IEnumerable<int>>()))
                  .Returns(new List<Book> { _removed, _present });

            Mocker.GetMock<IBookService>()
                  .Setup(s => s.GetBook(1))
                  .Returns(_removed);
        }

        [TearDown]
        public void TearDown()
        {
            ExceptionVerification.IgnoreErrors();
            ExceptionVerification.IgnoreWarns();
        }

        [Test]
        public void refreshing_a_book_removed_upstream_should_not_throw()
        {
            Assert.DoesNotThrow(() => Subject.Execute(new RefreshBookCommand(1)));
        }

        [Test]
        public void refreshing_a_book_removed_upstream_should_report_no_change()
        {
            Subject.RefreshBookInfo(_removed).Should().BeFalse();
        }

        [Test]
        public void bulk_refresh_should_continue_past_a_book_removed_upstream()
        {
            Subject.Execute(new BulkRefreshBookCommand(new List<int> { 1, 2 }));

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("222"), Times.Once());
        }

        // An author refresh looks up, on its own, each book of the author that its payload
        // doesn't list. Co-authored books are the usual case: Goodreads credits Good Omens to
        // Pratchett on its most-rated edition and to Gaiman on others.
        private Book GivenLocalBookOfAuthor(string authorForeignId)
        {
            var metadata = new AuthorMetadata { Id = 5, ForeignAuthorId = authorForeignId, Name = "Neil Gaiman" };
            var author = new Author { Id = 9, AuthorMetadataId = 5, Metadata = metadata, Path = "/books/Neil Gaiman" };
            var book = new Book
            {
                Id = 3,
                ForeignBookId = "4110990",
                Title = "Good Omens",
                AuthorMetadataId = 5,
                AuthorMetadata = metadata,
                Author = author,
                LastInfoSync = DateTime.UtcNow.AddDays(-90),
                Editions = new List<Edition>()
            };

            Mocker.GetMock<IAuthorService>()
                  .Setup(s => s.FindById(authorForeignId))
                  .Returns(author);

            Mocker.GetMock<ICheckIfBookShouldBeRefreshed>()
                  .Setup(s => s.ShouldRefresh(It.IsAny<Book>()))
                  .Returns<Book>(b => b.LastInfoSync < DateTime.UtcNow.AddHours(-12));

            Mocker.GetMock<IEditionService>()
                  .Setup(s => s.GetEditionsForRefresh(It.IsAny<int>(), It.IsAny<List<string>>()))
                  .Returns(new List<Edition>());

            return book;
        }

        private void GivenWorkCreditedTo(string authorForeignId)
        {
            var remote = new Book
            {
                ForeignBookId = "4110990",
                Title = "Good Omens",
                Editions = new List<Edition> { new Edition { ForeignEditionId = "12067", Title = "Good Omens", Monitored = true } }
            };

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("4110990"))
                  .Returns(Tuple.Create(authorForeignId, remote, new List<AuthorMetadata>
                  {
                      new AuthorMetadata { ForeignAuthorId = authorForeignId, Name = "Terry Pratchett" }
                  }));
        }

        private static Author CompletePayloadWithout()
        {
            return new Author { IsPartial = false, Books = new List<Book>() };
        }

        [Test]
        public void book_credited_upstream_to_another_author_should_stay_with_its_author()
        {
            var book = GivenLocalBookOfAuthor("1221698");
            GivenWorkCreditedTo("1654");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            book.AuthorMetadataId.Should().Be(5);
            Mocker.GetMock<IAddAuthorService>().Verify(s => s.AddAuthor(It.IsAny<Author>(), It.IsAny<bool>()), Times.Never());
            Mocker.GetMock<IProvideAuthorInfo>().Verify(s => s.GetAuthorInfo(It.IsAny<string>(), It.IsAny<bool>()), Times.Never());
        }

        [Test]
        public void book_missing_from_payload_should_be_refreshed_without_fetching_its_author_again()
        {
            var book = GivenLocalBookOfAuthor("1221698");
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("4110990"), Times.Once());
            Mocker.GetMock<IProvideAuthorInfo>().Verify(s => s.GetAuthorInfo(It.IsAny<string>(), It.IsAny<bool>()), Times.Never());
            book.LastInfoSync.Should().BeCloseTo(DateTime.UtcNow, TimeSpan.FromMinutes(1));
        }

        [Test]
        public void failed_lookup_of_a_missing_book_should_not_abort_the_author_refresh()
        {
            var book = GivenLocalBookOfAuthor("1221698");

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("4110990"))
                  .Throws(new BookInfoException("Unexpected response fetching book data (HTTP 502)"));

            Assert.DoesNotThrow(() => Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false));
        }

        [Test]
        public void missing_book_refreshed_recently_should_not_be_looked_up_again()
        {
            var book = GivenLocalBookOfAuthor("1221698");
            book.LastInfoSync = DateTime.UtcNow.AddHours(-1);
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo(It.IsAny<string>()), Times.Never());
        }
    }
}
