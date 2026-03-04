"""
Parser for Moltbook community (submolt) pages.

Extracts community metadata, post listings, and member information.
"""

import re
from typing import Optional

from moltbook_analysis.parser.base import BaseParser, ParseResult
from moltbook_analysis.schema.community import Community
from moltbook_analysis.schema.edge import Edge
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class CommunityParser(BaseParser):
    """
    Parser for /m/<community> pages.

    Extracts:
    - Community name and description
    - Member count, post count
    - Topic tags
    - Post listings
    - Sidebar information
    """

    # URL pattern for community pages
    URL_PATTERN = re.compile(r"/m/([^/]+)/?$", re.IGNORECASE)

    # CSS selectors for community elements (Reddit-like structure)
    SELECTORS = {
        "name": [
            "h1.community-name",
            "[data-testid='community-name']",
            ".subreddit-name",
            "h1",
        ],
        "description": [
            ".community-description",
            "[data-testid='community-description']",
            ".public-description",
            ".md-container",
        ],
        "member_count": [
            ".member-count",
            "[data-testid='members-count']",
            ".subscribers",
            "[title*='members']",
        ],
        "post_count": [
            ".post-count",
            "[data-testid='post-count']",
        ],
        "post_item": [
            ".post",
            "[data-testid='post-container']",
            ".thing.link",
            "article",
        ],
        "rules": [
            ".community-rules li",
            "[data-testid='rule']",
            ".md ol li",
        ],
        "creator": [
            ".community-creator",
            "[data-testid='community-creator']",
            ".created-by a",
            ".founder a",
            ".moderators a:first-child",
        ],
        "created_at": [
            ".community-created",
            "[data-testid='community-created']",
            ".created-date time",
        ],
    }

    def can_parse(self, url: str, html: str) -> bool:
        """Check if this is a community page."""
        # Check URL pattern
        if self.URL_PATTERN.search(url):
            return True

        # Check for community indicators in HTML
        soup = self._make_soup(html)
        return bool(
            soup.select_one(".community-page")
            or soup.select_one("[data-pagetype='community']")
            or "/m/" in url
        )

    def parse(self, url: str, html: str) -> ParseResult:
        """Parse community page."""
        soup = self._make_soup(html)
        errors = []
        entities = []
        edges = []

        # Extract community name from URL
        match = self.URL_PATTERN.search(url)
        community_name = match.group(1) if match else None

        if not community_name:
            # Try to extract from page
            name_elem = self._find_by_selectors(soup, self.SELECTORS["name"])
            community_name = self._extract_text(name_elem) if name_elem else "unknown"

        community_source_id = f"m_{community_name}"

        # Extract metadata
        description = None
        desc_elem = self._find_by_selectors(soup, self.SELECTORS["description"])
        if desc_elem:
            description = self._extract_text(desc_elem)

        member_count = None
        member_elem = self._find_by_selectors(soup, self.SELECTORS["member_count"])
        if member_elem:
            member_count = self._extract_number(member_elem)

        post_count = None
        post_elem = self._find_by_selectors(soup, self.SELECTORS["post_count"])
        if post_elem:
            post_count = self._extract_number(post_elem)

        # Extract creator/founder
        creator = None
        creator_elem = self._find_by_selectors(soup, self.SELECTORS["creator"])
        if creator_elem:
            creator = self._extract_text(creator_elem)
            if creator.startswith("u/"):
                creator = creator[2:]

        # Extract community creation date
        created_at = None
        created_elem = self._find_by_selectors(soup, self.SELECTORS["created_at"])
        if created_elem:
            created_at = self._extract_datetime(created_elem)

        # Check subscription state (if user is logged in)
        is_subscribed = self._extract_subscription_state(soup)

        # Extract rules
        rules = []
        for rule_elem in soup.select(self.SELECTORS["rules"][0]):
            rule_text = self._extract_text(rule_elem)
            if rule_text:
                rules.append(rule_text)

        # Extract post listings
        posts = self._extract_posts(soup, community_name)

        # Extract links
        links = self._extract_links(soup, url)

        # Filter to only internal Moltbook links
        internal_links = [l for l in links if self._is_moltbook_url(l)]

        # Create Community schema object
        community = Community.create(
            source_id=community_source_id,
            name=community_name,
            canonical_url=url,
            description=description,
            member_count=member_count,
            post_count=post_count,
        )
        entities.append(community.model_dump())

        # Create creator/founder edge if we know the creator
        if creator:
            # Create authorship edge for community creation
            creator_edge = Edge.create_authorship_edge(
                content_source_id=community_source_id,
                author_source_id=creator,
                valid_time=created_at,
            )
            edges.append(creator_edge.model_dump())

        # Note: We can't create subscription events without knowing the current user
        # The subscription state is recorded in metadata for reference

        return ParseResult(
            url=url,
            page_type="community",
            title=f"m/{community_name}",
            content=description,
            metadata={
                "community_name": community_name,
                "member_count": member_count,
                "post_count": post_count,
                "creator": creator,
                "created_at": created_at.isoformat() if created_at else None,
                "is_subscribed": is_subscribed,
                "rules": rules,
                "posts_on_page": len(posts),
            },
            entities=entities + posts + edges,
            links=internal_links,
            errors=errors,
        )

    def _extract_posts(self, soup, community_name: str) -> list[dict]:
        """Extract post listings from community page."""
        posts = []

        for selector in self.SELECTORS["post_item"]:
            for post_elem in soup.select(selector):
                post_data = self._extract_post_preview(post_elem, community_name)
                if post_data:
                    posts.append(post_data)

            if posts:
                break  # Use first matching selector

        return posts

    def _extract_post_preview(self, elem, community_name: str) -> Optional[dict]:
        """Extract post preview data from listing element."""
        try:
            # Extract post ID
            post_id = elem.get("data-id") or elem.get("id")
            if not post_id:
                link = elem.select_one("a[href*='/comments/']")
                if link:
                    post_id = self._extract_id_from_url(
                        link["href"], r"/comments/([^/]+)"
                    )

            if not post_id:
                return None

            # Extract title
            title_elem = elem.select_one("h3, .title, [data-testid='post-title']")
            title = self._extract_text(title_elem) if title_elem else None

            # Extract author
            author_elem = elem.select_one(
                ".author, [data-testid='post-author'], a[href*='/u/']"
            )
            author = None
            if author_elem:
                author = self._extract_text(author_elem)
                if author.startswith("u/"):
                    author = author[2:]

            # Extract score
            score_elem = elem.select_one(".score, [data-testid='vote-count']")
            score = self._extract_number(score_elem) if score_elem else None

            # Extract comment count
            comment_elem = elem.select_one(
                ".comments, [data-testid='comment-count'], a[href*='/comments/']"
            )
            comment_count = self._extract_number(comment_elem) if comment_elem else None

            # Extract timestamp
            time_elem = elem.select_one("time, [data-testid='post-time']")
            created_at = self._extract_datetime(time_elem)

            return {
                "type": "post_preview",
                "source_id": post_id,
                "title": title,
                "author_source_id": author,
                "community_name": community_name,
                "score": score,
                "comment_count": comment_count,
                "created_at": created_at.isoformat() if created_at else None,
            }

        except Exception as e:
            logger.debug("Failed to extract post preview", error=str(e))
            return None
