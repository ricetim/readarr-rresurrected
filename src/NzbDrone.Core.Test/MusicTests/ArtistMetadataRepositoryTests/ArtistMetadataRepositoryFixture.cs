using System;
using System.Collections.Generic;
using System.Linq;
using FizzWare.NBuilder;
using FluentAssertions;
using NUnit.Framework;
using NzbDrone.Common.Extensions;
using NzbDrone.Core.Books;
using NzbDrone.Core.Test.Framework;

namespace NzbDrone.Core.Test.MusicTests.AuthorRepositoryTests
{
    [TestFixture]

    public class AuthorMetadataRepositoryFixture : DbTest<AuthorMetadataRepository, AuthorMetadata>
    {
        private AuthorMetadataRepository _authorMetadataRepo;
        private List<AuthorMetadata> _metadataList;

        [SetUp]
        public void Setup()
        {
            _authorMetadataRepo = Mocker.Resolve<AuthorMetadataRepository>();
            _metadataList = Builder<AuthorMetadata>.CreateListOfSize(10).All().With(x => x.Id = 0).BuildList();
        }

        [Test]
        public void upsert_many_should_insert_list_of_new()
        {
            var updated = _authorMetadataRepo.UpsertMany(_metadataList);
            AllStoredModels.Should().HaveCount(_metadataList.Count);
            updated.Should().BeTrue();
        }

        [Test]
        public void upsert_many_should_upsert_existing_with_id_0()
        {
            var clone = _metadataList.JsonClone();
            var updated = _authorMetadataRepo.UpsertMany(clone);

            updated.Should().BeTrue();
            AllStoredModels.Should().HaveCount(_metadataList.Count);

            updated = _authorMetadataRepo.UpsertMany(_metadataList);
            updated.Should().BeFalse();
            AllStoredModels.Should().HaveCount(_metadataList.Count);
        }

        [Test]
        public void upsert_many_should_keep_stored_details_a_payload_leaves_out()
        {
            // A refresh can bring an author without a name or overview; release matching needs the name
            var stored = new AuthorMetadata { ForeignAuthorId = "1221698", TitleSlug = "1221698", Name = "Neil Gaiman", SortName = "neil gaiman", NameLastFirst = "Gaiman, Neil", SortNameLastFirst = "gaiman, neil", Overview = "Neil Gaiman is the author of..." };
            _authorMetadataRepo.UpsertMany(new List<AuthorMetadata> { stored });

            var remote = new AuthorMetadata { ForeignAuthorId = "1221698", TitleSlug = "1221698", Name = "", SortName = "", NameLastFirst = "", SortNameLastFirst = "", Overview = "" };
            _authorMetadataRepo.UpsertMany(new List<AuthorMetadata> { remote });

            var saved = AllStoredModels.Single();
            saved.Name.Should().Be("Neil Gaiman");
            saved.SortName.Should().Be("neil gaiman");
            saved.Overview.Should().Be("Neil Gaiman is the author of...");
            remote.Name.Should().Be("Neil Gaiman");
        }

        [Test]
        public void upsert_many_should_keep_a_stored_death_date()
        {
            // The profile that gives it can fail on a refresh; the author is still dead
            var stored = new AuthorMetadata { ForeignAuthorId = "1654", TitleSlug = "1654", Name = "Terry Pratchett", SortName = "terry pratchett", NameLastFirst = "Pratchett, Terry", SortNameLastFirst = "pratchett, terry", Died = new DateTime(2015, 3, 12, 7, 0, 0, DateTimeKind.Utc), Status = AuthorStatusType.Ended };
            _authorMetadataRepo.UpsertMany(new List<AuthorMetadata> { stored });

            var remote = new AuthorMetadata { ForeignAuthorId = "1654", TitleSlug = "1654", Name = "Terry Pratchett", SortName = "terry pratchett", NameLastFirst = "Pratchett, Terry", SortNameLastFirst = "pratchett, terry", Status = AuthorStatusType.Continuing };
            _authorMetadataRepo.UpsertMany(new List<AuthorMetadata> { remote });

            var saved = AllStoredModels.Single();
            saved.Died.Should().Be(new DateTime(2015, 3, 12, 7, 0, 0, DateTimeKind.Utc));
            saved.Status.Should().Be(AuthorStatusType.Ended);
        }

        [Test]
        public void upsert_many_should_take_new_details_from_a_payload()
        {
            var stored = new AuthorMetadata { ForeignAuthorId = "1221698", TitleSlug = "1221698", Name = "Neil Gaiman", SortName = "neil gaiman", NameLastFirst = "Gaiman, Neil", SortNameLastFirst = "gaiman, neil", Overview = "Old" };
            _authorMetadataRepo.UpsertMany(new List<AuthorMetadata> { stored });

            _authorMetadataRepo.UpsertMany(new List<AuthorMetadata> { new AuthorMetadata { ForeignAuthorId = "1221698", TitleSlug = "1221698", Name = "Neil Richard Gaiman", SortName = "neil richard gaiman", NameLastFirst = "Gaiman, Neil Richard", SortNameLastFirst = "gaiman, neil richard", Overview = "New" } });

            var saved = AllStoredModels.Single();
            saved.Name.Should().Be("Neil Richard Gaiman");
            saved.Overview.Should().Be("New");
        }

        [Test]
        public void upsert_many_should_upsert_mixed_list_of_old_and_new()
        {
            var clone = _metadataList.Take(5).ToList().JsonClone();
            var updated = _authorMetadataRepo.UpsertMany(clone);

            updated.Should().BeTrue();
            AllStoredModels.Should().HaveCount(clone.Count);

            updated = _authorMetadataRepo.UpsertMany(_metadataList);
            updated.Should().BeTrue();
            AllStoredModels.Should().HaveCount(_metadataList.Count);
        }
    }
}
