from bs4 import BeautifulSoup
import requests
import re

from typing import Union, List, Dict, Optional

from .ad import Ad
from .utils import format_price, build_url


class Search:
    def __init__(self, query: str = "", city: str = "minneapolis", category: str = "sss") -> None:
        """An abstraction for a Craigslist 'Search'. Similar to the 'Ad' this is
        also lazy and follows the same layout with the `fetch()` and `to_dict()`
        methods. 
        """
        self.query = query
        self.city = city
        self.category = category

        self.url = build_url(self.query, self.city, self.category)
        self.ads: List[Ad] = []

    def fetch(self, **kwargs) -> int: 
        headers = kwargs.pop("headers", None) or {"User-Agent": "Mozilla/5.0"}
        self.request = requests.get(self.url, headers=headers, **kwargs)
        if self.request.status_code == 200:
            parser = SearchParser(self.request.content)
            self.ads = parser.ads

        return self.request.status_code

    def to_dict(self) -> Dict:
        return {
            "query": self.query,
            "city": self.city,
            "category": self.category,
            "url": self.url,
            "ads": [ad.to_dict() for ad in self.ads]
        }


def fetch_search(query: str = "", city: str = "minneapolis", category: str = "sss", **kwargs) -> Search:
    """Functional implementation of a Craigslist search."""
    search = Search(query = query, city = city, category = category)
    search.fetch(**kwargs)
    return search


class SearchParser:
    def __init__(self, content: Union[str, bytes], **kwargs) -> None:
        self.soup = BeautifulSoup(content, "html.parser", **kwargs)

    @property
    def ads(self) -> List[Ad]:
        ads = []
        for ad_html in self.soup.find_all("li", class_="cl-static-search-result"):
            a_tag = ad_html.find("a")
            if not a_tag or "href" not in a_tag.attrs:
                continue
            url = a_tag["href"]

            title_elem = ad_html.find(class_="title")
            title = title_elem.text.strip() if title_elem else ""

            price_elem = ad_html.find(class_="price")
            price = None
            if price_elem and price_elem.text:
                try:
                    price = format_price(price_elem.text)
                except Exception:
                    price = None

            m = re.search(r"/(\d+)\.html", url)
            d_pid = int(m.group(1)) if m else None

            ads.append(
                Ad(
                    url = url,
                    title = title,
                    price = price,
                    d_pid = d_pid
                )
            )

        return ads
