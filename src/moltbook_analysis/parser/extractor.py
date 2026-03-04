"""
Structured data extractor for JSON-LD and microdata.

Extracts embedded structured data from HTML pages.
"""

import json
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class StructuredDataExtractor:
    """
    Extracts JSON-LD and microdata from HTML pages.

    Supports:
    - JSON-LD scripts
    - Microdata attributes
    - Open Graph meta tags
    - Twitter Card meta tags
    """

    def extract_all(self, html: str) -> dict[str, Any]:
        """
        Extract all structured data from HTML.

        Args:
            html: HTML content

        Returns:
            Dictionary with extracted data by type
        """
        soup = BeautifulSoup(html, "lxml")

        return {
            "json_ld": self._extract_json_ld(soup),
            "microdata": self._extract_microdata(soup),
            "open_graph": self._extract_open_graph(soup),
            "twitter_card": self._extract_twitter_card(soup),
            "meta": self._extract_meta_tags(soup),
        }

    def _extract_json_ld(self, soup: BeautifulSoup) -> list[dict]:
        """Extract JSON-LD scripts."""
        results = []

        for script in soup.find_all("script", type="application/ld+json"):
            try:
                content = script.string
                if content:
                    data = json.loads(content)
                    if isinstance(data, list):
                        results.extend(data)
                    else:
                        results.append(data)
            except json.JSONDecodeError as e:
                logger.debug("Failed to parse JSON-LD", error=str(e))

        return results

    def _extract_microdata(self, soup: BeautifulSoup) -> list[dict]:
        """Extract microdata items."""
        results = []

        for item in soup.find_all(itemscope=True):
            data = self._parse_microdata_item(item)
            if data:
                results.append(data)

        return results

    def _parse_microdata_item(self, element) -> Optional[dict]:
        """Parse a single microdata item."""
        try:
            item = {}

            # Get item type
            if element.has_attr("itemtype"):
                item["@type"] = element["itemtype"]

            # Get item id
            if element.has_attr("itemid"):
                item["@id"] = element["itemid"]

            # Get properties
            for prop in element.find_all(itemprop=True):
                # Skip nested items (handled separately)
                if prop.find_parent(itemscope=True) != element:
                    continue

                prop_name = prop["itemprop"]
                prop_value = self._get_microdata_value(prop)

                if prop_name in item:
                    # Convert to list for multiple values
                    if not isinstance(item[prop_name], list):
                        item[prop_name] = [item[prop_name]]
                    item[prop_name].append(prop_value)
                else:
                    item[prop_name] = prop_value

            return item if item else None

        except Exception as e:
            logger.debug("Failed to parse microdata item", error=str(e))
            return None

    def _get_microdata_value(self, element) -> Any:
        """Get value from a microdata property element."""
        # Check for nested item
        if element.has_attr("itemscope"):
            return self._parse_microdata_item(element)

        # Get value based on element type
        tag = element.name.lower()

        if tag == "meta":
            return element.get("content", "")
        elif tag in ("audio", "embed", "iframe", "img", "source", "track", "video"):
            return element.get("src", "")
        elif tag in ("a", "area", "link"):
            return element.get("href", "")
        elif tag == "object":
            return element.get("data", "")
        elif tag == "data":
            return element.get("value", element.get_text(strip=True))
        elif tag == "time":
            return element.get("datetime", element.get_text(strip=True))
        else:
            return element.get_text(strip=True)

    def _extract_open_graph(self, soup: BeautifulSoup) -> dict:
        """Extract Open Graph meta tags."""
        og_data = {}

        for meta in soup.find_all("meta", property=re.compile(r"^og:")):
            prop = meta.get("property", "")[3:]  # Remove 'og:' prefix
            content = meta.get("content", "")
            if prop and content:
                og_data[prop] = content

        return og_data

    def _extract_twitter_card(self, soup: BeautifulSoup) -> dict:
        """Extract Twitter Card meta tags."""
        twitter_data = {}

        for meta in soup.find_all("meta", attrs={"name": re.compile(r"^twitter:")}):
            name = meta.get("name", "")[8:]  # Remove 'twitter:' prefix
            content = meta.get("content", "")
            if name and content:
                twitter_data[name] = content

        return twitter_data

    def _extract_meta_tags(self, soup: BeautifulSoup) -> dict:
        """Extract common meta tags."""
        meta_data = {}

        # Standard meta tags
        meta_names = [
            "description",
            "keywords",
            "author",
            "robots",
            "viewport",
            "generator",
        ]

        for name in meta_names:
            meta = soup.find("meta", attrs={"name": name})
            if meta and meta.get("content"):
                meta_data[name] = meta["content"]

        # Title
        title = soup.find("title")
        if title:
            meta_data["title"] = title.get_text(strip=True)

        # Canonical URL
        canonical = soup.find("link", rel="canonical")
        if canonical and canonical.get("href"):
            meta_data["canonical"] = canonical["href"]

        return meta_data


class ContentExtractor:
    """
    Extracts main content from HTML pages.

    Uses heuristics to identify the main content area.
    """

    # Elements that typically contain main content
    CONTENT_SELECTORS = [
        "article",
        "main",
        "[role='main']",
        ".post-content",
        ".article-content",
        ".entry-content",
        "#content",
        ".content",
    ]

    # Elements to remove before extraction
    REMOVE_SELECTORS = [
        "script",
        "style",
        "nav",
        "header",
        "footer",
        "aside",
        ".sidebar",
        ".advertisement",
        ".ads",
        ".comment-form",
        ".related-posts",
    ]

    def extract_main_content(self, html: str) -> Optional[str]:
        """
        Extract main content text from HTML.

        Args:
            html: HTML content

        Returns:
            Main content text or None
        """
        soup = BeautifulSoup(html, "lxml")

        # Remove unwanted elements
        for selector in self.REMOVE_SELECTORS:
            for elem in soup.select(selector):
                elem.decompose()

        # Try to find main content container
        for selector in self.CONTENT_SELECTORS:
            content = soup.select_one(selector)
            if content:
                text = content.get_text(strip=True, separator="\n")
                if len(text) > 100:  # Minimum content length
                    return text

        # Fallback to body
        body = soup.find("body")
        if body:
            return body.get_text(strip=True, separator="\n")

        return None

    def extract_links_with_context(
        self, html: str, base_url: str
    ) -> list[dict]:
        """
        Extract links with surrounding context.

        Args:
            html: HTML content
            base_url: Base URL for resolving relative links

        Returns:
            List of link dictionaries with text and context
        """
        from urllib.parse import urljoin

        soup = BeautifulSoup(html, "lxml")
        links = []

        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]

            # Skip non-http links
            if href.startswith(("javascript:", "mailto:", "#")):
                continue

            absolute_url = urljoin(base_url, href)

            # Get link text
            link_text = a_tag.get_text(strip=True)

            # Get surrounding context
            parent = a_tag.parent
            context = ""
            if parent:
                context = parent.get_text(strip=True)[:200]

            # Get title attribute
            title = a_tag.get("title", "")

            links.append({
                "url": absolute_url,
                "text": link_text,
                "title": title,
                "context": context,
            })

        return links
