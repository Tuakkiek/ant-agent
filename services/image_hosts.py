"""Shared validation and matching for trusted image DNS hosts."""
import re


_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _valid_hostname(host):
    return (isinstance(host, str) and 0 < len(host) <= 253 and "." in host
            and all(_LABEL.fullmatch(label) for label in host.split(".")))


def _valid_pattern(pattern):
    return _valid_hostname(pattern[2:] if pattern.startswith("*.") else pattern)


def parse_image_hosts(value):
    """Accept exact DNS names or a single leading '*.' for subdomains only."""
    hosts = tuple(host.strip().lower() for host in value.split(",") if host.strip())
    if any(not _valid_pattern(host) for host in hosts):
        raise ValueError("Invalid image host allowlist")
    return hosts


def is_allowed_image_host(host, allowed_hosts):
    """Match complete DNS labels; '*.zdn.vn' excludes the apex 'zdn.vn'."""
    if not isinstance(host, str):
        return False
    host = host.lower()
    if not _valid_hostname(host):
        return False
    for pattern in allowed_hosts:
        pattern = pattern.lower()
        if not _valid_pattern(pattern):
            continue
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]):
                return True
        elif host == pattern:
            return True
    return False
