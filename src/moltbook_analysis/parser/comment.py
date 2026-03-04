"""
Parser for individual comment permalink pages.

Handles direct links to specific comments within threads.
"""

import re
from typing import Optional

from moltbook_analysis.parser.base import BaseParser, ParseResult
from moltbook_analysis.parser.post import PostParser
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class CommentParser(BaseParser):
    """
    Parser for /m/<community>/comments/<post_id>/comment/<comment_id> pages.

    This handles permalink pages for individual comments.
    Delegates most parsing to PostParser but focuses on the specific comment.
    """

    # URL pattern for comment permalink pages
    URL_PATTERN = re.compile(
        r"/m/([^/]+)/comments/([^/]+)/(?:comment/)?([^/]+)", re.IGNORECASE
    )

    def __init__(self, base_url: str = "https://moltbook.com") -> None:
        super().__init__(base_url)
        self._post_parser = PostParser(base_url)

    def can_parse(self, url: str, html: str) -> bool:
        """Check if this is a comment permalink page."""
        match = self.URL_PATTERN.search(url)
        if match and len(match.groups()) >= 3:
            # Has comment ID in URL
            return True
        return False

    def parse(self, url: str, html: str) -> ParseResult:
        """Parse comment permalink page."""
        soup = self._make_soup(html)
        errors = []

        # Extract IDs from URL
        match = self.URL_PATTERN.search(url)
        if not match:
            return ParseResult(
                url=url,
                page_type="comment",
                errors=["Could not extract comment ID from URL"],
            )

        community_name = match.group(1)
        post_id = match.group(2)
        comment_id = match.group(3)

        # Use post parser to get full context
        post_result = self._post_parser.parse(url, html)

        # Find the specific comment in entities
        target_comment = None
        for entity in post_result.entities:
            if (
                entity.get("identity", {}).get("source_id") == comment_id
                or entity.get("source_id") == comment_id
            ):
                target_comment = entity
                break

        # Extract focused comment content
        focused_content = None
        if target_comment:
            focused_content = target_comment.get("content", {}).get("text")

        # Build metadata focused on the comment
        metadata = {
            "comment_id": comment_id,
            "post_id": post_id,
            "community_name": community_name,
            "is_permalink": True,
        }

        # Merge with post metadata
        metadata.update({
            k: v for k, v in post_result.metadata.items()
            if k not in metadata
        })

        return ParseResult(
            url=url,
            page_type="comment",
            title=f"Comment in {post_result.title or post_id}",
            content=focused_content or post_result.content,
            metadata=metadata,
            entities=post_result.entities,
            links=post_result.links,
            errors=errors + post_result.errors,
        )
