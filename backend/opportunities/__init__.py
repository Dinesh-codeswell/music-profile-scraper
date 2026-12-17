"""Opportunity-provider contact discovery — a module separate from artist discovery.

Finds the people/organisations who *post* music opportunities (playlist curators,
online radios, magazines, IG feature pages, podcasts, YouTube channels, contest
organisers) and scrapes their public contact emails.

Pipeline (see ``pipeline.find_opportunity_contacts``):
  1. Ingest opportunities from pluggable source adapters (Songdew API, public
     curator directories, community/hashtag web search).
  2. Group opportunities by provider name.
  3. Extract each provider's email — directly when the source exposes it
     (Songdew ``partners_email``), otherwise via the shared free email waterfall
     after resolving the provider's social/website profiles.
  4. Dedupe by email + provider, rank, filter against persistent history, export.

Free-waterfall scope only: no logins, no API keys, no CAPTCHA solving, no paid
APIs. Reuses the low-level utilities (email_extractor, web_crawler, social
providers, email_verifier, export styling) but never the artist orchestration.
"""
from __future__ import annotations

from .pipeline import find_opportunity_contacts

__all__ = ["find_opportunity_contacts"]