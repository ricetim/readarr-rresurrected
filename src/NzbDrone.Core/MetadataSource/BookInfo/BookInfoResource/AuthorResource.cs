using System;
using System.Collections.Generic;

namespace NzbDrone.Core.MetadataSource.BookInfo
{
    public class AuthorResource
    {
        public int ForeignId { get; set; }
        public string Name { get; set; }
        public string Description { get; set; }
        public string ImageUrl { get; set; }
        public string Url { get; set; }
        public int RatingCount { get; set; }
        public double AverageRating { get; set; }
        public List<WorkResource> Works { get; set; }
        public List<SeriesResource> Series { get; set; }
        public string Kca { get; set; }
        public bool Partial { get; set; }

        // The author's series list may be cut short, so a series missing from it may still exist
        public bool SeriesIncomplete { get; set; }

        // From the author's profile when Goodreads has them; a death date means no new books
        public DateTime? Born { get; set; }
        public DateTime? Died { get; set; }
        public int TotalBookCount { get; set; }
    }
}
