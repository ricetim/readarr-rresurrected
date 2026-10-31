using FluentAssertions;
using NUnit.Framework;
using NzbDrone.Core.Books;
using NzbDrone.Core.Test.Framework;

namespace NzbDrone.Core.Test.Books
{
    [TestFixture]
    public class AuthorFixture : CoreTest
    {
        [Test]
        public void refresh_without_a_name_should_keep_the_clean_name()
        {
            // Release matching compares clean names; a payload whose books couldn't be fetched has no name
            var local = new Author { CleanName = "neilgaiman" };

            local.UseMetadataFrom(new Author { CleanName = "" });

            local.CleanName.Should().Be("neilgaiman");
        }

        [Test]
        public void refresh_should_take_a_new_clean_name()
        {
            var local = new Author { CleanName = "neilgaiman" };

            local.UseMetadataFrom(new Author { CleanName = "neilrichardgaiman" });

            local.CleanName.Should().Be("neilrichardgaiman");
        }
    }
}
