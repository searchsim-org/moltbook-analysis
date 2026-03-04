"""
Parser for Moltbook post pages.

Extracts post content, metadata, and comment threads.
"""

import re
from typing import Optional

from moltbook_analysis.parser.base import BaseParser, ParseResult
from moltbook_analysis.schema.content_item import ContentItem
from moltbook_analysis.schema.edge import Edge
from moltbook_analysis.schema.interaction_event import EventType, InteractionEvent
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class PostParser(BaseParser):
    """
    Parser for post pages.

    Handles URL formats:
    - /post/<id> (Moltbook native)
    - /m/<community>/comments/<id> (Reddit-style)

    Extracts:
    - Post title and body
    - Author information
    - Vote counts
    - Comment threads
    - Timestamps
    """

    # URL patterns for post pages
    URL_PATTERN_DIRECT = re.compile(r"/post/([a-f0-9-]+)", re.IGNORECASE)
    URL_PATTERN_COMMENTS = re.compile(r"/m/([^/]+)/comments/([^/]+)", re.IGNORECASE)

    # CSS selectors for post elements
    SELECTORS = {
        "title": [
            "h1.post-title",
            "[data-testid='post-title']",
            ".title a",
            "h1",
        ],
        "body": [
            ".post-body",
            "[data-testid='post-content']",
            ".usertext-body",
            ".md",
            "article .content",
        ],
        "author": [
            ".post-author",
            "[data-testid='post-author']",
            ".author",
            "a[href*='/u/']",
        ],
        "community": [
            ".post-community",
            "[data-testid='post-community']",
            "a[href*='/m/']",
            ".subreddit",
            ".community-name",
        ],
        "score": [
            ".post-score",
            "[data-testid='vote-count']",
            ".score",
            ".upvotes",
        ],
        "timestamp": [
            "time.post-time",
            "[data-testid='post-timestamp']",
            "time",
            ".live-timestamp",
        ],
        "comment_count": [
            ".comment-count",
            "[data-testid='comment-count']",
            ".comments-count",
        ],
        "comment": [
            ".comment",
            "[data-testid='comment']",
            ".thing.comment",
            ".comment-container",
        ],
    }

    def can_parse(self, url: str, html: str) -> bool:
        """Check if this is a post page."""
        return bool(
            self.URL_PATTERN_DIRECT.search(url) or
            self.URL_PATTERN_COMMENTS.search(url)
        )

    def _extract_community_from_html(self, soup) -> Optional[str]:
        """
        Extract community name from HTML content.

        Used when URL is /post/<id> format without community in path.
        """
        # Try community selectors
        for selector in self.SELECTORS["community"]:
            elem = soup.select_one(selector)
            if elem:
                # Check if it's a link to /m/
                href = elem.get("href", "")
                if "/m/" in href:
                    # Extract from URL like /m/community_name
                    match = re.search(r"/m/([^/?#]+)", href)
                    if match:
                        return match.group(1)

                # Try text content
                text = self._extract_text(elem)
                if text:
                    # Remove common prefixes
                    text = text.strip()
                    if text.startswith("m/"):
                        return text[2:]
                    if text.startswith("/m/"):
                        return text[3:]
                    # If it looks like a community name
                    if re.match(r"^[a-zA-Z0-9_-]+$", text):
                        return text

        # Fallback: look for any link containing /m/
        for link in soup.select("a[href*='/m/']"):
            href = link.get("href", "")
            match = re.search(r"/m/([^/?#]+)", href)
            if match:
                community = match.group(1)
                # Skip common navigation links
                if community not in ("all", "popular", "home"):
                    return community

        return "unknown"

    def parse(self, url: str, html: str) -> ParseResult:
        """Parse post page."""
        soup = self._make_soup(html)
        errors = []
        entities = []
        edges = []

        # Extract IDs from URL - try both patterns
        post_id = None
        community_name = None

        # Try direct /post/<id> pattern first
        match_direct = self.URL_PATTERN_DIRECT.search(url)
        if match_direct:
            post_id = match_direct.group(1)
            # Extract community from HTML
            community_name = self._extract_community_from_html(soup)

        # Try /m/<community>/comments/<id> pattern
        if not post_id:
            match_comments = self.URL_PATTERN_COMMENTS.search(url)
            if match_comments:
                community_name = match_comments.group(1)
                post_id = match_comments.group(2)

        if not post_id:
            return ParseResult(
                url=url,
                page_type="post",
                errors=["Could not extract post ID from URL"],
            )

        # Extract post title
        title_elem = self._find_by_selectors(soup, self.SELECTORS["title"])
        title = self._extract_text(title_elem) if title_elem else None

        # Extract post body
        body_elem = self._find_by_selectors(soup, self.SELECTORS["body"])
        body = self._extract_text(body_elem) if body_elem else None
        body_html = str(body_elem) if body_elem else None

        # Extract author
        author_elem = self._find_by_selectors(soup, self.SELECTORS["author"])
        author = None
        if author_elem:
            author = self._extract_text(author_elem)
            if author.startswith("u/") or author.startswith("@"):
                author = author.lstrip("u/").lstrip("@")

        # Extract vote details (score, upvotes, downvotes)
        vote_container = self._find_by_selectors(soup, [".vote-buttons", ".voting", ".post"])
        score, upvotes, downvotes = self._extract_vote_details(vote_container or soup)

        # Fallback to basic score extraction
        if score is None:
            score_elem = self._find_by_selectors(soup, self.SELECTORS["score"])
            score = self._extract_number(score_elem) if score_elem else None

        # Extract timestamp
        time_elem = self._find_by_selectors(soup, self.SELECTORS["timestamp"])
        created_at = self._extract_datetime(time_elem)

        # Extract comment count
        comment_count_elem = self._find_by_selectors(
            soup, self.SELECTORS["comment_count"]
        )
        comment_count = (
            self._extract_number(comment_count_elem)
            if comment_count_elem
            else None
        )

        # Extract mentions from post body
        mentions = self._extract_mentions(body) if body else []

        # Create ContentItem for the post
        post = ContentItem.create_post(
            source_id=post_id,
            title=title or "",
            text=body,
            canonical_url=url,
            author_source_id=author,
            community_source_id=f"m_{community_name}",
            created_at=created_at,
            score=score,
            comment_count=comment_count,
        )
        # Add upvotes/downvotes if available
        if upvotes is not None:
            post.metrics.upvotes = upvotes
        if downvotes is not None:
            post.metrics.downvotes = downvotes
        # Add mentions to relations
        if mentions:
            post.relations.mentions_source_ids = mentions
        entities.append(post.model_dump())

        # Create authorship edge
        if author:
            auth_edge = Edge.create_authorship_edge(
                content_source_id=post_id,
                author_source_id=author,
                community_source_id=f"m_{community_name}",
                valid_time=created_at,
            )
            edges.append(auth_edge.model_dump())

        # Create mention edges and events
        for mentioned_user in mentions:
            # Create mention edge
            mention_edge = Edge.create_mention_edge(
                content_source_id=post_id,
                mentioned_actor_source_id=mentioned_user,
                community_source_id=f"m_{community_name}",
                valid_time=created_at,
            )
            edges.append(mention_edge.model_dump())

            # Create mention event (if we know the author)
            if author:
                mention_event = InteractionEvent.create(
                    event_type=EventType.MENTION,
                    actor_source_id=author,
                    object_source_id=post_id,
                    target_actor_source_id=mentioned_user,
                    community_source_id=f"m_{community_name}",
                )
                entities.append(mention_event.model_dump())

        # Extract comments
        comments, comment_edges = self._extract_comments(
            soup, post_id, community_name
        )
        entities.extend(comments)
        edges.extend(comment_edges)

        # Extract links
        links = self._extract_links(soup, url)
        internal_links = [l for l in links if self._is_moltbook_url(l)]

        return ParseResult(
            url=url,
            page_type="post",
            title=title,
            content=body,
            metadata={
                "post_id": post_id,
                "community_name": community_name,
                "author": author,
                "score": score,
                "upvotes": upvotes,
                "downvotes": downvotes,
                "comment_count": comment_count,
                "created_at": created_at.isoformat() if created_at else None,
                "comments_extracted": len(comments),
                "mentions_extracted": len(mentions),
            },
            entities=entities + edges,
            links=internal_links,
            errors=errors,
        )

    def _extract_comments(
        self, soup, post_id: str, community_name: str
    ) -> tuple[list[dict], list[dict]]:
        """
        Extract comment tree from post page.

        Returns:
            Tuple of (comments, edges)
        """
        comments = []
        edges = []

        for selector in self.SELECTORS["comment"]:
            comment_elements = soup.select(selector)
            if comment_elements:
                for elem in comment_elements:
                    comment, comment_edges = self._extract_single_comment(
                        elem, post_id, community_name
                    )
                    if comment:
                        comments.append(comment)
                        edges.extend(comment_edges)
                break

        return comments, edges

    def _extract_single_comment(
        self, elem, post_id: str, community_name: str
    ) -> tuple[Optional[dict], list[dict]]:
        """Extract a single comment from its element."""
        edges = []

        try:
            # Extract comment ID
            comment_id = elem.get("data-id") or elem.get("id")
            if not comment_id:
                # Try to find from permalink
                permalink = elem.select_one("a.permalink, a[href*='/comment/']")
                if permalink:
                    comment_id = self._extract_id_from_url(
                        permalink.get("href", ""), r"/comment/([^/]+)"
                    )

            if not comment_id:
                return None, []

            # Extract parent ID
            parent_id = elem.get("data-parent") or elem.get("data-parent-id")
            if not parent_id:
                # Check if nested under another comment
                parent_elem = elem.find_parent(class_="comment")
                if parent_elem:
                    parent_id = parent_elem.get("data-id") or parent_elem.get("id")

            # Default to post as parent
            if not parent_id:
                parent_id = post_id

            # Extract author
            author_elem = elem.select_one(".author, [data-testid='comment-author']")
            author = None
            if author_elem:
                author = self._extract_text(author_elem)
                author = author.lstrip("u/").lstrip("@")

            # Extract body
            body_elem = elem.select_one(
                ".comment-body, [data-testid='comment-content'], .md"
            )
            body = self._extract_text(body_elem) if body_elem else None

            # Extract mentions from comment body
            mentions = self._extract_mentions(body) if body else []

            # Extract vote details
            score, upvotes, downvotes = self._extract_vote_details(elem)
            if score is None:
                score_elem = elem.select_one(".score, [data-testid='vote-count']")
                score = self._extract_number(score_elem) if score_elem else None

            # Extract timestamp
            time_elem = elem.select_one("time")
            created_at = self._extract_datetime(time_elem)

            # Create comment ContentItem
            comment = ContentItem.create_comment(
                source_id=comment_id,
                text=body or "",
                parent_source_id=parent_id,
                thread_root_source_id=post_id,
                author_source_id=author,
                community_source_id=f"m_{community_name}",
                created_at=created_at,
                score=score,
            )
            # Add upvotes/downvotes if available
            if upvotes is not None:
                comment.metrics.upvotes = upvotes
            if downvotes is not None:
                comment.metrics.downvotes = downvotes
            # Add mentions to relations
            if mentions:
                comment.relations.mentions_source_ids = mentions

            # Create mention edges and events for comment
            for mentioned_user in mentions:
                mention_edge = Edge.create_mention_edge(
                    content_source_id=comment_id,
                    mentioned_actor_source_id=mentioned_user,
                    community_source_id=f"m_{community_name}",
                    valid_time=created_at,
                )
                edges.append(mention_edge.model_dump())

                if author:
                    mention_event = InteractionEvent.create(
                        event_type=EventType.MENTION,
                        actor_source_id=author,
                        object_source_id=comment_id,
                        target_actor_source_id=mentioned_user,
                        community_source_id=f"m_{community_name}",
                        thread_root_source_id=post_id,
                        parent_source_id=parent_id,
                    )
                    edges.append(mention_event.model_dump())

            # Create reply edge
            reply_edge = Edge.create_reply_edge(
                child_source_id=comment_id,
                parent_source_id=parent_id,
                thread_root_source_id=post_id,
                community_source_id=f"m_{community_name}",
                valid_time=created_at,
            )
            edges.append(reply_edge.model_dump())

            # Create authorship edge
            if author:
                auth_edge = Edge.create_authorship_edge(
                    content_source_id=comment_id,
                    author_source_id=author,
                    community_source_id=f"m_{community_name}",
                    valid_time=created_at,
                )
                edges.append(auth_edge.model_dump())

            return comment.model_dump(), edges

        except Exception as e:
            logger.debug("Failed to extract comment", error=str(e))
            return None, []
