from bs4 import BeautifulSoup
import requests
import re
import json

from typing import Optional, Union, List, Dict

from .utils import format_price


class Ad:
    def __init__(
        self, 
        url: str, 
        price: Optional[float] = None, 
        title: Optional[str] = None, 
        d_pid: Optional[int] = None,
        description: Optional[str] = None,
        attributes: Optional[Dict] = None,
        image_urls: Optional[List[str]] = None,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        location: Optional[str] = None,
    ) -> None:
        """An abstraction for a Craigslist 'Ad'. At the bare minimum you need a
        `url` to define an ad. Although, at search-time, information such as the
        price, title, and d_pid can additionallly be computed. If not provided,
        these are computed lazily if the user fetches the ad information with 
        `ad.fetch()`.
        """
        self.url = url
        self.price = price
        self.title = title
        self.d_pid = d_pid
        self.description = description
        self.attributes = attributes or {}
        self.image_urls = image_urls or []
        self.latitude = latitude
        self.longitude = longitude
        self.location = location

    def __repr__(self) -> str:
        if (self.title is None) or (self.price is None):
            return f"< {self.url} >"

        return f"< {self.title} (${self.price}): {self.url} >"

    def fetch(self, **kwargs) -> int:
        """Fetch additional data from the url of the ad."""
        headers = kwargs.pop("headers", None) or {"User-Agent": "Mozilla/5.0"}
        self.request = requests.get(self.url, headers=headers, **kwargs)
        if self.request.status_code == 200:
            parser = AdParser(self.request.content)
            self.price = parser.price if parser.price is not None else self.price
            self.title = parser.title or self.title
            self.d_pid = parser.d_pid or self.d_pid
            self.description = parser.description
            self.attributes = parser.attributes
            self.image_urls = parser.image_urls
            self.metadata = parser.metadata
            self.latitude = parser.latitude or self.latitude
            self.longitude = parser.longitude or self.longitude
            self.location = parser.location or self.location

        return self.request.status_code

    def to_dict(self) -> Dict:
        return {
            "url": self.url,
            "price": self.price,
            "title": self.title,
            "d_pid": self.d_pid,
            "description": self.description,
            "image_urls": self.image_urls,
            "attributes": self.attributes,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "location": self.location,
        }


def fetch_ad(url: str, **kwargs) -> Ad:
    """Functional way to fetch the ad information given a url."""
    ad = Ad(url = url)
    ad.fetch(**kwargs)
    return ad


class AdParser:
    def __init__(self, content: Union[str, bytes], **kwargs) -> None:
        self.soup = BeautifulSoup(content, "html.parser", **kwargs)

        # Parse JSON-LD if present for high-fidelity structured data
        self._json_ld: Dict = {}
        for s in self.soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(s.string)
                if data.get("@type") == "Product":
                    self._json_ld = data
                    break
            except Exception:
                pass

        # Remove QR text. This is important when parsing the description. 
        for qr in self.soup.find_all("p", class_="print-qrcode-label"):
            qr.decompose()

    @property
    def url(self) -> str:
        og_url = self.soup.find("meta", property="og:url")
        if og_url and og_url.get("content"):
            return og_url["content"]
        canonical = self.soup.find("link", rel="canonical")
        if canonical and canonical.get("href"):
            return canonical["href"]
        return ""

    @property
    def price(self) -> Optional[float]:
        element = self.soup.find("span", class_="price")
        if element is not None and element.text.strip():
            try:
                return format_price(element.text)
            except Exception:
                pass
        # Fallback to json-ld
        if self._json_ld and "offers" in self._json_ld:
            offers = self._json_ld["offers"]
            if isinstance(offers, dict) and "price" in offers:
                try:
                    return float(offers["price"])
                except Exception:
                    pass
        return None

    @property
    def title(self) -> str:
        elem = self.soup.find("span", id="titletextonly")
        if elem and elem.text.strip():
            return elem.text.strip()
        if self._json_ld and "name" in self._json_ld:
            return self._json_ld["name"]
        if self.soup.title:
            return self.soup.title.text.strip()
        return ""

    @property
    def d_pid(self) -> Optional[int]:
        # Try URL first
        m = re.search(r"/(\d+)\.html", self.url)
        if m:
            return int(m.group(1))
        # Try postinginfo
        for p in self.soup.find_all(class_="postinginfo"):
            m2 = re.search(r"post id:\s*(\d+)", p.text)
            if m2:
                return int(m2.group(1))
        # Try userpostingid links
        m3 = re.search(r"userpostingid=(\d+)", self.soup.text)
        if m3:
            return int(m3.group(1))
        return None

    @property
    def description(self) -> str:
        body = self.soup.find("section", id="postingbody")
        if body:
            return body.get_text(separator="\n", strip=True)
        if self._json_ld and "description" in self._json_ld:
            return self._json_ld["description"]
        return ""

    @property
    def attributes(self) -> Dict:
        attrs = {}
        # Modern Craigslist DOM: <div class="attr"><span class="labl">...</span><span class="valu">...</span></div>
        for attr_div in self.soup.find_all("div", class_="attr"):
            labl = attr_div.find("span", class_="labl")
            valu = attr_div.find("span", class_="valu")
            if labl and valu:
                k = labl.text.rstrip(":").strip()
                v = valu.text.strip()
                attrs[k] = v
            else:
                year_span = attr_div.find("span", class_="year")
                makemodel_span = attr_div.find("span", class_="makemodel")
                if year_span and year_span.text.strip():
                    attrs["year"] = year_span.text.strip()
                if makemodel_span and makemodel_span.text.strip():
                    attrs["makemodel"] = makemodel_span.text.strip()

        # Legacy Craigslist DOM: <p class="attrgroup"><span>key: val</span></p>
        if not attrs:
            for attr_group in self.soup.find_all("p", class_="attrgroup"):
                for attr in attr_group.find_all("span"):
                    kv = attr.text.split(": ")
                    if len(kv) == 2:
                        attrs[kv[0].strip()] = kv[1].strip()

        return attrs

    @property
    def image_urls(self) -> List[str]:
        # JSON-LD has the full resolution list
        if self._json_ld and "image" in self._json_ld:
            img = self._json_ld["image"]
            if isinstance(img, list):
                return img
            elif isinstance(img, str):
                return [img]
        # Legacy thumbnails
        urls = [a.get("href") for a in self.soup.find_all("a", class_="thumb") if a.get("href")]
        return urls

    @property
    def latitude(self) -> Optional[float]:
        map_div = self.soup.find("div", id="map")
        if map_div and map_div.get("data-latitude"):
            try:
                return float(map_div["data-latitude"])
            except Exception:
                pass
        if self._json_ld:
            try:
                return float(self._json_ld["offers"]["availableAtOrFrom"]["geo"]["latitude"])
            except Exception:
                pass
        return None

    @property
    def longitude(self) -> Optional[float]:
        map_div = self.soup.find("div", id="map")
        if map_div and map_div.get("data-longitude"):
            try:
                return float(map_div["data-longitude"])
            except Exception:
                pass
        if self._json_ld:
            try:
                return float(self._json_ld["offers"]["availableAtOrFrom"]["geo"]["longitude"])
            except Exception:
                pass
        return None

    @property
    def location(self) -> Optional[str]:
        if self._json_ld:
            try:
                addr = self._json_ld["offers"]["availableAtOrFrom"]["address"]
                parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("postalCode")]
                return ", ".join([p for p in parts if p])
            except Exception:
                pass
        return None

    @property
    def metadata(self) -> List[BeautifulSoup]:
        return self.soup.find_all("meta")
