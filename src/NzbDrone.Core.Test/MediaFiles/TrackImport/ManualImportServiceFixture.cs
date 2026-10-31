using System;
using System.Collections.Generic;
using System.IO.Abstractions;
using System.Linq;
using FluentAssertions;
using Moq;
using NUnit.Framework;
using NzbDrone.Common.Disk;
using NzbDrone.Core.Books;
using NzbDrone.Core.Download;
using NzbDrone.Core.MediaFiles.BookImport;
using NzbDrone.Core.MediaFiles.BookImport.Manual;
using NzbDrone.Core.MetadataSource;
using NzbDrone.Core.MetadataSource.BookInfo;
using NzbDrone.Core.Parser.Model;
using NzbDrone.Core.Qualities;
using NzbDrone.Core.RootFolders;
using NzbDrone.Core.Test.Framework;
using NzbDrone.Test.Common;

namespace NzbDrone.Core.Test.MediaFiles.TrackImport
{
    // Manually importing a file as an edition the library doesn't have yet looks that edition up
    [TestFixture]
    public class ManualImportServiceFixture : CoreTest<ManualImportService>
    {
        private Book _book;
        private List<ImportDecision<LocalBook>> _decisions;

        [SetUp]
        public void SetUp()
        {
            var author = new Author { Id = 1, Path = "/books/Author" };
            _book = new Book { Id = 2, ForeignBookId = "book", Title = "Book" };

            Mocker.GetMock<IAuthorService>().Setup(s => s.GetAuthor(1)).Returns(author);
            Mocker.GetMock<IBookService>().Setup(s => s.GetBook(2)).Returns(_book);

            Mocker.GetMock<IRootFolderService>()
                  .Setup(s => s.GetBestRootFolder(It.IsAny<string>()))
                  .Returns(new RootFolder { Path = "/books" });

            var fileInfo = new Mock<IFileInfo>();
            fileInfo.SetupGet(f => f.Length).Returns(100);
            fileInfo.SetupGet(f => f.LastWriteTimeUtc).Returns(DateTime.UtcNow);
            Mocker.GetMock<IDiskProvider>()
                  .Setup(s => s.GetFileInfo(It.IsAny<string>()))
                  .Returns(fileInfo.Object);

            Mocker.GetMock<IImportApprovedBooks>()
                  .Setup(s => s.Import(It.IsAny<List<ImportDecision<LocalBook>>>(), It.IsAny<bool>(), null, It.IsAny<ImportMode>()))
                  .Callback<List<ImportDecision<LocalBook>>, bool, DownloadClientItem, ImportMode>((d, r, i, m) => _decisions = d)
                  .Returns(new List<ImportResult>());
        }

        private void GivenMetadataEditions(params string[] editionIds)
        {
            var remote = new Book
            {
                ForeignBookId = "book",
                Editions = editionIds.Select(id => new Edition { ForeignEditionId = id }).ToList()
            };

            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("book", It.IsAny<string>()))
                  .Returns(Tuple.Create("author", remote, new List<AuthorMetadata>()));
        }

        private void Import(string editionId, int files = 1)
        {
            Subject.Execute(new ManualImportCommand
            {
                Files = Enumerable.Range(1, files).Select(i => new ManualImportFile
                {
                    Path = $"/downloads/Book/Part {i}.mp3",
                    AuthorId = 1,
                    BookId = 2,
                    ForeignEditionId = editionId,
                    Quality = new QualityModel(Quality.MP3)
                }).ToList(),
                ImportMode = ImportMode.Auto
            });
        }

        [Test]
        public void should_ask_the_metadata_for_the_edition_being_imported()
        {
            GivenMetadataEditions("popular", "999");

            Import("999");

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("book", "999"), Times.Once());
            _decisions.Single().Item.Edition.ForeignEditionId.Should().Be("999");
        }

        [Test]
        public void should_reject_a_file_whose_edition_the_metadata_does_not_return()
        {
            GivenMetadataEditions("popular");

            Import("999");

            _decisions.Single().Approved.Should().BeFalse();
            ExceptionVerification.ExpectedWarns(1);
        }

        [Test]
        public void should_look_up_an_edition_once_for_all_its_files()
        {
            // An audiobook can have dozens of files, and each lookup costs Goodreads requests
            GivenMetadataEditions("popular", "999");

            Import("999", files: 20);

            Mocker.GetMock<IProvideBookInfo>().Verify(s => s.GetBookInfo("book", "999"), Times.Once());
            _decisions.Should().HaveCount(20).And.OnlyContain(d => d.Item.Edition.ForeignEditionId == "999");
        }

        [Test]
        public void should_say_the_lookup_failed_rather_than_the_edition_was_not_found()
        {
            Mocker.GetMock<IProvideBookInfo>()
                  .Setup(s => s.GetBookInfo("book", It.IsAny<string>()))
                  .Throws(new BookInfoException("Unexpected response fetching book data (HTTP 502)"));

            Import("999");

            _decisions.Single().Rejections.Single().Reason.Should().Contain("Couldn't look up edition 999");
            ExceptionVerification.ExpectedWarns(2);
        }
    }
}
