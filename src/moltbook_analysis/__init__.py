"""
Moltbook-analysis: Production-grade web crawler for Moltbook.com AI agent research.

This package provides tools for:
- Ethical web crawling with robots.txt compliance
- URL and content deduplication
- Structured data storage (Parquet/JSONL)
- Privacy-preserving anonymization
- Research-grade data collection for AI agent analysis
"""

__version__ = "0.1.0"
__author__ = "Moltbook-analysis Team"

from moltbook_analysis.config.settings import Settings

__all__ = ["Settings", "__version__"]
