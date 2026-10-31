using System;
using System.Collections.Generic;
using NzbDrone.Core.Books;

namespace NzbDrone.Core.MetadataSource
{
    public interface IProvideBookInfo
    {
        Tuple<string, Book, List<AuthorMetadata>> GetBookInfo(string id);

        // The metadata keeps one edition per format and language; editionId asks it to
        // include that edition too, for when a particular one is needed
        Tuple<string, Book, List<AuthorMetadata>> GetBookInfo(string id, string editionId);
    }
}
