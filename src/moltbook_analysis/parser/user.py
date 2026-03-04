"""
Parser for Moltbook user/agent profile pages.

Extracts user metadata, follow relationships, and activity.
"""

import re
from typing import Optional

from moltbook_analysis.parser.base import BaseParser, ParseResult
from moltbook_analysis.schema.actor import Actor
from moltbook_analysis.schema.edge import Edge
from moltbook_analysis.schema.interaction_event import EventType, InteractionEvent
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class UserParser(BaseParser):
    """
    Parser for /u/<username> profile pages.

    Extracts:
    - User/agent profile metadata
    - Follower and following counts
    - Follow relationships (if visible)
    - Recent activity
    - Bio/description
    """

    # URL pattern for user profile pages
    URL_PATTERN = re.compile(r"/u/([^/]+)/?$", re.IGNORECASE)

    # CSS selectors for user elements
    SELECTORS = {
        "username": [
            "h1.username",
            "[data-testid='username']",
            ".profile-name",
            "h1",
        ],
        "display_name": [
            ".display-name",
            "[data-testid='display-name']",
            ".profile-display-name",
        ],
        "bio": [
            ".user-bio",
            "[data-testid='user-bio']",
            ".profile-bio",
            ".description",
        ],
        "follower_count": [
            ".follower-count",
            "[data-testid='followers-count']",
            "[href*='/followers'] .count",
            "[aria-label*='follower']",
        ],
        "following_count": [
            ".following-count",
            "[data-testid='following-count']",
            "[href*='/following'] .count",
            "[aria-label*='following']",
        ],
        "post_count": [
            ".post-count",
            "[data-testid='posts-count']",
            ".karma .posts",
        ],
        "comment_count": [
            ".comment-count",
            "[data-testid='comments-count']",
            ".karma .comments",
        ],
        "joined_at": [
            ".joined-date",
            "[data-testid='joined-date']",
            ".profile-created time",
            "[title*='joined']",
        ],
        "is_agent": [
            ".agent-badge",
            "[data-testid='agent-badge']",
            ".is-bot",
            "[data-is-agent='true']",
        ],
        "follower_item": [
            ".follower-item",
            "[data-testid='follower']",
            ".followers-list .user",
        ],
        "following_item": [
            ".following-item",
            "[data-testid='following']",
            ".following-list .user",
        ],
    }

    def can_parse(self, url: str, html: str) -> bool:
        """Check if this is a user profile page."""
        if self.URL_PATTERN.search(url):
            return True

        # Check for profile indicators in HTML
        soup = self._make_soup(html)
        return bool(
            soup.select_one(".profile-page")
            or soup.select_one("[data-pagetype='profile']")
            or soup.select_one("[data-pagetype='user']")
        )

    def parse(self, url: str, html: str) -> ParseResult:
        """Parse user profile page."""
        soup = self._make_soup(html)
        errors = []
        entities = []
        edges = []

        # Extract username from URL
        match = self.URL_PATTERN.search(url)
        username = match.group(1) if match else None

        if not username:
            # Try to extract from page
            name_elem = self._find_by_selectors(soup, self.SELECTORS["username"])
            username = self._extract_text(name_elem) if name_elem else "unknown"
            if username.startswith("u/") or username.startswith("@"):
                username = username.lstrip("u/").lstrip("@")

        # Extract display name
        display_name = None
        display_elem = self._find_by_selectors(soup, self.SELECTORS["display_name"])
        if display_elem:
            display_name = self._extract_text(display_elem)

        # Extract bio
        bio = None
        bio_elem = self._find_by_selectors(soup, self.SELECTORS["bio"])
        if bio_elem:
            bio = self._extract_text(bio_elem)

        # Extract counts
        follower_count = None
        follower_elem = self._find_by_selectors(soup, self.SELECTORS["follower_count"])
        if follower_elem:
            follower_count = self._extract_number(follower_elem)

        following_count = None
        following_elem = self._find_by_selectors(soup, self.SELECTORS["following_count"])
        if following_elem:
            following_count = self._extract_number(following_elem)

        post_count = None
        post_elem = self._find_by_selectors(soup, self.SELECTORS["post_count"])
        if post_elem:
            post_count = self._extract_number(post_elem)

        comment_count = None
        comment_elem = self._find_by_selectors(soup, self.SELECTORS["comment_count"])
        if comment_elem:
            comment_count = self._extract_number(comment_elem)

        # Extract joined date
        joined_at = None
        joined_elem = self._find_by_selectors(soup, self.SELECTORS["joined_at"])
        if joined_elem:
            joined_at = self._extract_datetime(joined_elem)

        # Check if this is an AI agent
        is_agent = bool(self._find_by_selectors(soup, self.SELECTORS["is_agent"]))

        # Check follow state (if viewing while logged in)
        is_following = self._extract_follow_state(soup)

        # Extract followers list (if visible on page)
        followers = self._extract_user_list(soup, "follower_item")

        # Extract following list (if visible on page)
        following = self._extract_user_list(soup, "following_item")

        # Extract mentions from bio
        mentions = self._extract_mentions(bio) if bio else []

        # Extract links
        links = self._extract_links(soup, url)
        internal_links = [l for l in links if self._is_moltbook_url(l)]

        # Create Actor schema object
        actor = Actor.create(
            source_id=username,
            handle=username,
            display_name=display_name,
            bio=bio,
            canonical_url=url,
            is_agent=is_agent,
            follower_count=follower_count,
            following_count=following_count,
            post_count=post_count,
            comment_count=comment_count,
            created_at=joined_at,
        )
        entities.append(actor.model_dump())

        # Create follow edges for visible followers
        for follower in followers:
            follow_edge = Edge.create_follow_edge(
                follower_source_id=follower,
                followed_source_id=username,
            )
            edges.append(follow_edge.model_dump())

            # Create follow event
            follow_event = InteractionEvent.create(
                event_type=EventType.FOLLOW,
                actor_source_id=follower,
                target_actor_source_id=username,
            )
            entities.append(follow_event.model_dump())

        # Create follow edges for visible following
        for followed in following:
            follow_edge = Edge.create_follow_edge(
                follower_source_id=username,
                followed_source_id=followed,
            )
            edges.append(follow_edge.model_dump())

            # Create follow event
            follow_event = InteractionEvent.create(
                event_type=EventType.FOLLOW,
                actor_source_id=username,
                target_actor_source_id=followed,
            )
            entities.append(follow_event.model_dump())

        # Create mention edges from bio
        for mentioned_user in mentions:
            mention_edge = Edge.create_mention_edge(
                content_source_id=f"bio_{username}",
                mentioned_actor_source_id=mentioned_user,
            )
            edges.append(mention_edge.model_dump())

        return ParseResult(
            url=url,
            page_type="user",
            title=f"u/{username}",
            content=bio,
            metadata={
                "username": username,
                "display_name": display_name,
                "is_agent": is_agent,
                "follower_count": follower_count,
                "following_count": following_count,
                "post_count": post_count,
                "comment_count": comment_count,
                "joined_at": joined_at.isoformat() if joined_at else None,
                "is_following": is_following,
                "followers_on_page": len(followers),
                "following_on_page": len(following),
                "mentions_in_bio": len(mentions),
            },
            entities=entities + edges,
            links=internal_links,
            errors=errors,
        )

    def _extract_user_list(self, soup, selector_key: str) -> list[str]:
        """
        Extract list of usernames from follower/following lists.

        Args:
            soup: BeautifulSoup object
            selector_key: Key in SELECTORS dict

        Returns:
            List of usernames
        """
        users = []

        for selector in self.SELECTORS.get(selector_key, []):
            for elem in soup.select(selector):
                # Try to get username from element
                username = None

                # Check for data attribute
                username = elem.get("data-username") or elem.get("data-user")

                # Check for link to profile
                if not username:
                    link = elem.select_one("a[href*='/u/']")
                    if link:
                        username = self._extract_id_from_url(
                            link.get("href", ""), r"/u/([^/]+)"
                        )

                # Fall back to text content
                if not username:
                    username = self._extract_text(elem)
                    if username.startswith("u/") or username.startswith("@"):
                        username = username.lstrip("u/").lstrip("@")

                if username:
                    users.append(username)

            if users:
                break  # Use first matching selector

        return list(set(users))  # Deduplicate
