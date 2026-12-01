#!/usr/bin/env python3
"""Queue public portfolio and project links for editorial review."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from ipaddress import ip_address
import json
from pathlib import Path
import re
import socket
from time import sleep
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

from crawl import Document, save_json


ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = 'SDFBook/1.0 (public portfolio research)'
MAX_BYTES = 1_200_000
PLATFORMS = {
    'behance.net', 'brunch.co.kr', 'cafe24.com', 'facebook.com', 'instagram.com',
    'kakao.com', 'linktr.ee', 'naver.com', 'naver.me', 'smartstore.naver.com',
    'threads.net', 'tiktok.com', 'x.com', 'youtube.com', 'youtu.be',
}
PROJECT_LINK = re.compile(
    r'\b(?:work|works|projects?|portfolio|case[-_ ]stud(?:y|ies)|exhibitions?|collection|collections|archive|new[-_ ]arrivals)\b'
    r'|작업물|작업|작품|프로젝트|포트폴리오|컬렉션|전시|아카이브',
    re.I,
)
SKIP_LINK = re.compile(
    r'\b(?:sign[-_ ]in|login|register|signup|privacy|terms|account|cart|checkout|contact)\b|로그인|문의|이용약관',
    re.I,
)


def public_url(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {'https', 'http'} or not parts.hostname
                or parts.username or parts.password or parts.port not in {None, 443, 80}
                or '.' not in parts.hostname or parts.hostname.endswith(('.local', '.internal', '.localhost'))):
            return ''
    except ValueError:
        return ''
    return urlunsplit(parts._replace(fragment=''))


def host_key(host):
    return host.lower().removeprefix('www.').rstrip('.')


def require_public_host(host):
    addresses = {item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    if not addresses or not all(ip_address(value).is_global for value in addresses):
        raise ValueError('Non-public host')


class SiteRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        target = public_url(new_url)
        old_host = urlsplit(req.full_url).hostname
        new_host = urlsplit(target).hostname
        if not target or host_key(old_host) != host_key(new_host):
            raise HTTPError(req.full_url, code, 'Redirect to another site', headers, fp)
        if new_host != old_host:
            require_public_host(new_host)
        return super().redirect_request(req, fp, code, msg, headers, target)


def request_text(opener, url, timeout):
    parts = urlsplit(url)
    netloc = parts.netloc.encode('idna').decode('ascii')
    encoded = urlunsplit(parts._replace(netloc=netloc, path=quote(parts.path, safe="/%:@!$&'()*+,;=-._~"),
                                        query=quote(parts.query, safe="%:@!$&'()*+,;=/?-._~")))
    req = Request(encoded, headers={'User-Agent': USER_AGENT, 'Accept': 'text/html,text/plain'})
    with opener.open(req, timeout=timeout) as response:
        if response.headers.get_content_maintype() != 'text':
            raise ValueError('No text response')
        return response.read(MAX_BYTES).decode(response.headers.get_content_charset() or 'utf-8', errors='replace'), response.url


def allowed_homepage(opener, homepage, timeout):
    robots_url = urljoin(homepage, '/robots.txt')
    try:
        robots_text, _ = request_text(opener, robots_url, timeout)
    except HTTPError as error:
        return error.code in {404, 410}
    if robots_text.lstrip().lower().startswith(('<!doctype html', '<html')):
        return True
    robots = RobotFileParser()
    robots.parse(robots_text.splitlines())
    return robots.can_fetch(USER_AGENT, homepage)


def project_links(html, page_url):
    root = Document(html).root
    found = {}
    for anchor in root.select(tag='a'):
        href = anchor.attrs.get('href') or ''
        if not href or href.startswith(('#', 'mailto:', 'tel:', 'javascript:')):
            continue
        url = public_url(urljoin(page_url, href))
        parts = urlsplit(url)
        if not url or host_key(parts.hostname) != host_key(urlsplit(page_url).hostname):
            continue
        path = unquote(parts.path).strip('/')
        label = anchor.text()
        if not path or SKIP_LINK.search(path + ' ' + label):
            continue
        if PROJECT_LINK.search(path) or PROJECT_LINK.search(label):
            found.setdefault(url, {'url': url, 'label': label[:100] or path, 'status': 'candidate'})
    return list(found.values())[:12]


def scan(homepage, timeout):
    host = urlsplit(homepage).hostname
    op = build_opener(SiteRedirects())
    outcome = {'homepage': homepage, 'status': 'unreachable', 'candidates': []}
    try:
        require_public_host(host)
        if not allowed_homepage(op, homepage, timeout):
            outcome['status'] = 'robots_unavailable_or_disallowed'
            return outcome
        sleep(0.35)
        html, page_url = request_text(op, homepage, timeout)
        outcome['homepage'] = page_url
        outcome['candidates'] = project_links(html, page_url)
        outcome['status'] = 'candidates_found' if outcome['candidates'] else 'no_project_links_found'
    except HTTPError as error:
        outcome['http_status'] = error.code
    except (OSError, LookupError, ValueError, RecursionError):
        pass
    return outcome


def is_platform(host):
    return any(host == site or host.endswith('.' + site) for site in PLATFORMS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--roster', type=Path, default=ROOT / 'data' / 'exhibitors.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'data' / 'research-queue.json')
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--timeout', type=float, default=7, help='connection timeout in seconds')
    parser.add_argument('--links-only', action='store_true', help='reuse published links without visiting any site')
    args = parser.parse_args()
    if args.workers < 1 or args.timeout <= 0:
        parser.error('Use a positive worker count and timeout.')

    roster = json.loads(args.roster.read_text(encoding='utf-8'))
    rows = []
    sites = {}
    for item in roster['exhibitors']:
        profiles = []
        for link in item['links']:
            url = public_url(link['url'])
            if not url:
                continue
            parts = urlsplit(url)
            host = host_key(parts.hostname)
            profile = {'url': url, 'host': host, 'kind': link['kind']}
            if is_platform(host):
                profile['status'] = 'published_platform_link'
            else:
                profile['status'] = 'published_website_link'
                homepage = urlunsplit(parts._replace(path='/', query=''))
                sites.setdefault(host, {'homepage': homepage, 'status': 'unscanned', 'candidates': []})
            profiles.append(profile)
        rows.append({
            'slug': item['slug'],
            'name_ko': item['name_ko'],
            'source_url': item['source_url'],
            'published_links': profiles,
            'status': 'ready_for_editorial_review' if profiles else 'no_published_links',
        })
    if not args.links_only:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            tasks = {host: pool.submit(scan, site['homepage'], args.timeout) for host, site in sites.items()}
            for index, (host, task) in enumerate(tasks.items(), start=1):
                sites[host] = task.result()
                if index % 20 == 0 or index == len(tasks):
                    print(f'Brand sites {index}/{len(tasks)}', flush=True)

    data = {
        'source_url': roster['source_url'],
        'year': roster['year'],
        'updated_at': datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds'),
        'purpose': 'Public brand and homepage links for editorial verification of project titles and dates.',
        'exhibitors': rows,
        'sites': sites,
        'site_statuses': dict(Counter(site['status'] for site in sites.values())),
    }
    save_json(args.output, data)
    print(f'{len(rows)} exhibitors, {len(sites)} distinct non-platform sites. Wrote {args.output}', flush=True)


if __name__ == '__main__':
    main()
