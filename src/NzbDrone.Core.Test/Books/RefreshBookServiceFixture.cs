using System;
using System.Collections.Generic;
using System.Linq;
using FluentAssertions;
using Moq;
using NUnit.Framework;
using NzbDrone.Core.Books;
using NzbDrone.Core.Books.Commands;
using NzbDrone.Core.Exceptions;
using NzbDrone.Core.MediaFiles;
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
                  .Setup(s => s.GetBookInfo("111", It.IsAny<string>()))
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

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("222", It.IsAny<string>()), Times.Once());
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
                  .Setup(s => s.GetBookInfo("4110990", It.IsAny<string>()))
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
        public void refreshing_a_book_should_look_it_up_by_its_monitored_edition()
        {
            // bookinfo finds a work from one of its editions, since Goodreads challenges the
            // work's editions page (issue #20)
            var book = GivenLocalBookOfAuthor("1221698");
            book.Editions = new List<Edition>
            {
                new Edition { Id = 11, ForeignEditionId = "popular", Ratings = new Ratings { Votes = 1000, Value = 4 } },
                new Edition { Id = 12, ForeignEditionId = "chosen", Monitored = true }
            };
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("4110990", "chosen"), Times.Once());
        }

        [Test]
        public void refreshing_a_book_without_a_monitored_edition_should_look_it_up_by_one_with_files()
        {
            var book = GivenLocalBookOfAuthor("1221698");
            book.Editions = new List<Edition>
            {
                new Edition { Id = 11, ForeignEditionId = "popular", Ratings = new Ratings { Votes = 1000, Value = 4 } },
                new Edition { Id = 12, ForeignEditionId = "with-file" }
            };
            Mocker.GetMock<IMediaFileService>()
                  .Setup(s => s.GetFilesByBook(3))
                  .Returns(new List<BookFile> { new BookFile { EditionId = 12 } });
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("4110990", "with-file"), Times.Once());
        }

        [Test]
        public void book_missing_from_payload_should_be_refreshed_without_fetching_its_author_again()
        {
            var book = GivenLocalBookOfAuthor("1221698");
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("4110990", It.IsAny<string>()), Times.Once());
            Mocker.GetMock<IProvideAuthorInfo>().Verify(s => s.GetAuthorInfo(It.IsAny<string>(), It.IsAny<bool>()), Times.Never());
            book.LastInfoSync.Should().BeCloseTo(DateTime.UtcNow, TimeSpan.FromMinutes(1));
        }

        [Test]
        public void failed_lookup_of_a_missing_book_should_not_abort_the_author_refresh()
        {
            var book = GivenLocalBookOfAuthor("1221698");

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("4110990", It.IsAny<string>()))
                  .Throws(new BookInfoException("Unexpected response fetching book data (HTTP 502)"));

            Assert.DoesNotThrow(() => Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false));
        }

        [TestCase(null)]
        [TestCase(48)]
        public void missing_book_not_refreshed_in_12_hours_should_be_looked_up(int? hoursAgo)
        {
            // Books added from search or a list have never been synced
            var book = GivenLocalBookOfAuthor("1221698");
            book.LastInfoSync = hoursAgo.HasValue ? DateTime.UtcNow.AddHours(-hoursAgo.Value) : null;
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("4110990", It.IsAny<string>()), Times.Once());
        }

        [Test]
        public void refreshing_a_book_should_fail_when_the_metadata_service_fails()
        {
            // The user's own refresh should show the failure, not complete as if nothing was wrong
            var book = GivenLocalBookOfAuthor("1221698");

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("4110990", It.IsAny<string>()))
                  .Throws(new BookInfoException("Unexpected response fetching book data (HTTP 502)"));

            Assert.Throws<BookInfoException>(() => Subject.RefreshBookInfo(book));
        }

        [Test]
        public void missing_book_refreshed_recently_should_not_be_looked_up_again()
        {
            var book = GivenLocalBookOfAuthor("1221698");
            book.LastInfoSync = DateTime.UtcNow.AddHours(-1);
            GivenWorkCreditedTo("1221698");

            Subject.RefreshBookInfo(book, new List<Book>(), CompletePayloadWithout(), false);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo(It.IsAny<string>(), It.IsAny<string>()), Times.Never());
        }

        [Test]
        public void refresh_should_keep_editions_the_user_chose_or_has_files_for()
        {
            // The metadata lists one edition per format and language, so the edition a user added
            // the book with, or imported a file as, is often missing from it
            var book = GivenLocalBookOfAuthor("1221698");
            var chosen = new Edition { Id = 11, ForeignEditionId = "chosen", BookId = 3, Monitored = true, ManualAdd = true };
            var withFile = new Edition { Id = 12, ForeignEditionId = "with-file", BookId = 3 };
            var gone = new Edition { Id = 13, ForeignEditionId = "gone", BookId = 3 };

            // A second monitored edition, still listed, as a database can hold
            var alsoMonitored = new Edition { Id = 14, ForeignEditionId = "listed", BookId = 3, Title = "Good Omens", Monitored = true };

            Mocker.GetMock<IEditionService>()
                  .Setup(s => s.GetEditionsForRefresh(3, It.IsAny<List<string>>()))
                  .Returns(new List<Edition> { chosen, withFile, gone, alsoMonitored });
            Mocker.GetMock<IMediaFileService>()
                  .Setup(s => s.GetFilesByBook(3))
                  .Returns(new List<BookFile> { new BookFile { EditionId = 12 } });

            var remote = new Book
            {
                ForeignBookId = "4110990",
                Title = "Good Omens",
                AuthorMetadata = book.AuthorMetadata.Value,
                Editions = new List<Edition>
                {
                    new Edition { ForeignEditionId = "popular", Title = "Good Omens", Monitored = true },
                    new Edition { ForeignEditionId = "listed", Title = "Good Omens" }
                }
            };

            List<Edition> deleted = null;
            List<Edition> added = null;
            List<Edition> updated = null;
            Mocker.GetMock<IRefreshEditionService>()
                  .Setup(s => s.RefreshEditionInfo(It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Tuple<Edition, Edition>>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<bool>()))
                  .Callback<List<Edition>, List<Edition>, List<Tuple<Edition, Edition>>, List<Edition>, List<Edition>, List<Edition>, bool>((a, u, m, d, t, r, f) =>
                  {
                      added = a;
                      updated = u;
                      deleted = d;
                  });

            Subject.RefreshBookInfo(book, new List<Book> { remote }, new Author { Books = new List<Book> { remote } }, false);

            deleted.Select(x => x.ForeignEditionId).Should().Equal("gone");
            chosen.Monitored.Should().BeTrue();
            added.Should().ContainSingle().Which.Monitored.Should().BeFalse();
            updated.Should().ContainSingle(x => x.ForeignEditionId == "listed").Which.Monitored.Should().BeFalse();
        }

        [Test]
        public void refresh_should_keep_every_edition_when_the_metadata_lists_only_some()
        {
            // Goodreads' XML API gives one or two of a work's editions; every other one the book
            // had was deleted (issue #20)
            var book = GivenLocalBookOfAuthor("1221698");
            var chosen = new Edition { Id = 11, ForeignEditionId = "chosen", BookId = 3, Monitored = true };
            var other = new Edition { Id = 12, ForeignEditionId = "other", BookId = 3 };

            Mocker.GetMock<IEditionService>()
                  .Setup(s => s.GetEditionsForRefresh(3, It.IsAny<List<string>>()))
                  .Returns(new List<Edition> { chosen, other });
            Mocker.GetMock<IMediaFileService>()
                  .Setup(s => s.GetFilesByBook(3))
                  .Returns(new List<BookFile>());

            var remote = new Book
            {
                ForeignBookId = "4110990",
                Title = "Good Omens",
                AuthorMetadata = book.AuthorMetadata.Value,
                EditionsIncomplete = true,
                Editions = new List<Edition> { new Edition { ForeignEditionId = "listed", Title = "Good Omens", Monitored = true } }
            };

            List<Edition> deleted = null;
            List<Edition> added = null;
            Mocker.GetMock<IRefreshEditionService>()
                  .Setup(s => s.RefreshEditionInfo(It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Tuple<Edition, Edition>>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<bool>()))
                  .Callback<List<Edition>, List<Edition>, List<Tuple<Edition, Edition>>, List<Edition>, List<Edition>, List<Edition>, bool>((a, u, m, d, t, r, f) =>
                  {
                      added = a;
                      deleted = d;
                  });

            Subject.RefreshBookInfo(book, new List<Book> { remote }, new Author { Books = new List<Book> { remote } }, false);

            deleted.Should().BeEmpty();
            chosen.Monitored.Should().BeTrue();
            added.Should().ContainSingle().Which.Monitored.Should().BeFalse();
        }

        [Test]
        public void refresh_with_some_editions_should_not_move_the_monitor_to_a_new_one()
        {
            // A single book's refresh sends its monitored edition, and bookinfo answers with it and
            // the work's best book, which the metadata marks monitored as its most popular edition
            var book = GivenLocalBookOfAuthor("1221698");
            var chosen = new Edition { Id = 11, ForeignEditionId = "chosen", BookId = 3, Title = "Good Omens", Monitored = true };

            Mocker.GetMock<IEditionService>()
                  .Setup(s => s.GetEditionsForRefresh(3, It.IsAny<List<string>>()))
                  .Returns(new List<Edition> { chosen });
            Mocker.GetMock<IMediaFileService>()
                  .Setup(s => s.GetFilesByBook(3))
                  .Returns(new List<BookFile>());

            var remote = new Book
            {
                ForeignBookId = "4110990",
                Title = "Good Omens",
                AuthorMetadata = book.AuthorMetadata.Value,
                EditionsIncomplete = true,
                Editions = new List<Edition>
                {
                    new Edition { ForeignEditionId = "best", Title = "Good Omens", Monitored = true, Ratings = new Ratings { Votes = 1000, Value = 4 } },
                    new Edition { ForeignEditionId = "chosen", Title = "Good Omens" }
                }
            };

            List<Edition> added = null;
            Mocker.GetMock<IRefreshEditionService>()
                  .Setup(s => s.RefreshEditionInfo(It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Tuple<Edition, Edition>>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<List<Edition>>(), It.IsAny<bool>()))
                  .Callback<List<Edition>, List<Edition>, List<Tuple<Edition, Edition>>, List<Edition>, List<Edition>, List<Edition>, bool>((a, u, m, d, t, r, f) => added = a);

            Subject.RefreshBookInfo(book, new List<Book> { remote }, new Author { Books = new List<Book> { remote } }, false);

            chosen.Monitored.Should().BeTrue();
            added.Should().ContainSingle().Which.Monitored.Should().BeFalse();
        }
    }
}
