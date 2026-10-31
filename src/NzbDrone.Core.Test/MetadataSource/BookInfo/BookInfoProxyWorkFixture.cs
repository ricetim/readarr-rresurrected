using System.Net;
using FluentAssertions;
using Moq;
using NUnit.Framework;
using NzbDrone.Common.Http;
using NzbDrone.Core.MetadataSource;
using NzbDrone.Core.MetadataSource.BookInfo;
using NzbDrone.Core.Test.Framework;

namespace NzbDrone.Core.Test.MetadataSource.BookInfo
{
    // Payloads of /work/{id}, which looks up a single book
    [TestFixture]
    public class BookInfoProxyWorkFixture : CoreTest<BookInfoProxy>
    {
        [SetUp]
        public void SetUp()
        {
            var factory = new HttpRequestBuilder("http://test/{route}").CreateFactory();
            Mocker.GetMock<IMetadataRequestBuilder>()
                  .Setup(x => x.GetRequestBuilder())
                  .Returns(factory);
        }

        private void GivenWork(string json)
        {
            Mocker.GetMock<IHttpClient>()
                  .Setup(x => x.Get(It.IsAny<HttpRequest>()))
                  .Returns<HttpRequest>(r => new HttpResponse(r, new HttpHeader(), json, HttpStatusCode.OK));
        }

        private static string Edition(int id, int ratings, int authorId)
        {
            return $@"{{""ForeignId"": {id}, ""Title"": ""Good Omens"", ""RatingCount"": {ratings}, ""AverageRating"": 4.2, ""Contributors"": [{{""ForeignId"": {authorId}, ""Role"": ""Author""}}]}}";
        }

        // Readarr files a work under the primary author of its most-rated edition. A metadata
        // server that lists only the author the work was fetched for leaves that author unknown.
        [Test]
        public void work_whose_most_rated_edition_credits_an_unlisted_author_should_use_a_listed_one()
        {
            GivenWork($@"{{""ForeignId"": 4110990, ""Title"": ""Good Omens"", ""Books"": [{Edition(12067, 900000, 1654)}, {Edition(12070, 10, 1221698)}],
                         ""Authors"": [{{""ForeignId"": 1221698, ""Name"": ""Neil Gaiman""}}]}}");

            var result = Subject.GetBookInfo("4110990");

            result.Item3.Should().Contain(x => x.ForeignAuthorId == result.Item1)
                .Which.Name.Should().Be("Neil Gaiman");
        }

        [Test]
        public void work_listing_the_author_of_its_most_rated_edition_should_use_it()
        {
            GivenWork($@"{{""ForeignId"": 4110990, ""Title"": ""Good Omens"", ""Books"": [{Edition(12067, 900000, 1654)}, {Edition(12070, 10, 1221698)}],
                         ""Authors"": [{{""ForeignId"": 1221698, ""Name"": ""Neil Gaiman""}}, {{""ForeignId"": 1654, ""Name"": ""Terry Pratchett""}}]}}");

            Subject.GetBookInfo("4110990").Item1.Should().Be("1654");
        }

        [Test]
        public void work_listing_a_series_twice_should_link_it_once()
        {
            var series = @"{""ForeignId"": 45175, ""Title"": ""Discworld"", ""LinkItems"": [{""ForeignWorkId"": 4110990, ""PositionInSeries"": ""1"", ""SeriesPosition"": 1, ""Primary"": true}]}";
            GivenWork($@"{{""ForeignId"": 4110990, ""Title"": ""Good Omens"", ""Books"": [{Edition(12067, 900000, 1654)}],
                         ""Series"": [{series}, {series}],
                         ""Authors"": [{{""ForeignId"": 1654, ""Name"": ""Terry Pratchett""}}]}}");

            var book = Subject.GetBookInfo("4110990").Item2;

            book.SeriesLinks.Value.Should().ContainSingle()
                .Which.Series.Value.ForeignSeriesId.Should().Be("45175");
        }
    }
}
