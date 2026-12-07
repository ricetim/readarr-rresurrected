using System.Linq;
using System.Net;
using FluentAssertions;
using Moq;
using NUnit.Framework;
using NzbDrone.Common.Http;
using NzbDrone.Core.MetadataSource;
using NzbDrone.Core.MetadataSource.BookInfo;
using NzbDrone.Core.MetadataSource.Goodreads;
using NzbDrone.Core.Test.Framework;
using NzbDrone.Test.Common;

namespace NzbDrone.Core.Test.MetadataSource.BookInfo
{
    // A failed search said only "Unable to communicate with ReadarrAPI, returning status code:
    // InternalServerError"; bookinfo explains what went wrong, such as Goodreads blocking it.
    [TestFixture]
    public class BookInfoProxySearchErrorFixture : CoreTest<BookInfoProxy>
    {
        private const string Blocked = "Goodreads is blocking getBookByLegacyId requests from this instance (WAFForbiddenException); bookinfo will try again in about 15 minutes";

        [SetUp]
        public void SetUp()
        {
            var factory = new HttpRequestBuilder("http://test/{route}").CreateFactory();
            Mocker.GetMock<IMetadataRequestBuilder>()
                  .Setup(x => x.GetRequestBuilder())
                  .Returns(factory);

            Mocker.GetMock<IGoodreadsSearchProxy>()
                  .Setup(x => x.Search(It.IsAny<string>()))
                  .Returns(new[] { 54493401, 119255205 }.Select(id => new SearchJsonResource { BookId = id, WorkId = id, Author = new AuthorJsonResource { Id = 1 } }).ToList());
        }

        [Test]
        public void failed_search_should_say_what_the_metadata_service_reported()
        {
            Mocker.GetMock<IHttpClient>()
                  .Setup(x => x.Post<BulkBookResource>(It.IsAny<HttpRequest>()))
                  .Returns<HttpRequest>(r => throw new HttpException(new HttpResponse(r, new HttpHeader(), $"{{\"detail\": \"{Blocked}\"}}", HttpStatusCode.BadGateway)));

            var ex = Assert.Throws<BookInfoException>(() => Subject.SearchForNewBook("project hail mary", null, false));

            ex.Message.Should().Contain(Blocked);
            ExceptionVerification.IgnoreWarns();
        }

        [Test]
        public void failed_search_without_an_explanation_should_give_the_status()
        {
            Mocker.GetMock<IHttpClient>()
                  .Setup(x => x.Post<BulkBookResource>(It.IsAny<HttpRequest>()))
                  .Returns<HttpRequest>(r => throw new HttpException(new HttpResponse(r, new HttpHeader(), "Internal Server Error", HttpStatusCode.InternalServerError)));

            var ex = Assert.Throws<BookInfoException>(() => Subject.SearchForNewBook("project hail mary", null, false));

            ex.Message.Should().Contain("HTTP 500");
            ExceptionVerification.IgnoreWarns();
        }

        [Test]
        public void failed_search_with_an_empty_explanation_should_give_the_status()
        {
            Mocker.GetMock<IHttpClient>()
                  .Setup(x => x.Post<BulkBookResource>(It.IsAny<HttpRequest>()))
                  .Returns<HttpRequest>(r => throw new HttpException(new HttpResponse(r, new HttpHeader(), "{\"detail\": \"\"}", HttpStatusCode.BadGateway)));

            var ex = Assert.Throws<BookInfoException>(() => Subject.SearchForNewBook("project hail mary", null, false));

            ex.Message.Should().Contain("HTTP 502");
            ExceptionVerification.IgnoreWarns();
        }
    }
}
