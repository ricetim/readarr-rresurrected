from __future__ import annotations

import os

# The XML API is held to a request a second (BOOKINFO_XML_RATE); tests mock it and needn't wait
os.environ.setdefault("BOOKINFO_XML_RATE", "1000")
