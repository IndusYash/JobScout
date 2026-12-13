"""Pluggable public discovery source adapters and registry."""

from applications.jobscout.sources.adapters import (
    ArbeitnowAdapter,
    DiscoverySourceAdapter,
    GreenhouseAdapter,
    HackerNewsHiringAdapter,
    HimalayasAdapter,
    JobicyAdapter,
    JobSpyAdapter,
    LeverAdapter,
    RedditHiringAdapter,
    RemoteOKAdapter,
    RemotiveAdapter,
    RssFeedAdapter,
    SourceRegistry,
    WeWorkRemotelyAdapter,
)

__all__ = [
    "ArbeitnowAdapter",
    "DiscoverySourceAdapter",
    "GreenhouseAdapter",
    "HackerNewsHiringAdapter",
    "HimalayasAdapter",
    "JobSpyAdapter",
    "JobicyAdapter",
    "LeverAdapter",
    "RedditHiringAdapter",
    "RemoteOKAdapter",
    "RemotiveAdapter",
    "RssFeedAdapter",
    "SourceRegistry",
    "WeWorkRemotelyAdapter",
]
