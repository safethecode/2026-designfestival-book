#!/usr/bin/env python3
"""Refresh the official Seoul Design Festival catalog and its local image cache."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
SITE = 'https://seoul.designfestival.co.kr'
HOST = urlsplit(SITE).hostname
AGENT = 'SDFBook/1.0 (catalog research)'
VOID_TAGS = set('area base br col embed hr img input link meta param source track wbr'.split())
PARAGRAPH_TAGS = {'p', 'br', 'li'}
IMAGE_EXTENSIONS = {
    'image/jpeg': '.jpg',
    'image/png': '.png',
    'image/webp': '.webp',
    'image/gif': '.gif',
    'image/avif': '.avif',
}


class Fetcher:
    def __init__(self, interval, host=HOST):
        self.interval = interval
        self.host = host
        self.last_start = 0
        self.lock = Lock()

    def read(self, url, expected):
        if urlsplit(url).hostname != self.host:
            raise ValueError(f'Unexpected official source host: {url}')
        request = Request(
            quote(url, safe=':/?&=%+@#[]-,;!$()~'),
            headers={'User-Agent': AGENT, 'Accept': expected + '/*'},
        )
        for attempt in range(3):
            with self.lock:
                sleep(max(0, self.interval - (monotonic() - self.last_start)))
                self.last_start = monotonic()
            try:
                with urlopen(request, timeout=25) as response:
                    kind = response.headers.get_content_type()
                    if not kind.startswith(expected + '/'):
                        raise ValueError(f'Unexpected content type {kind}: {url}')
                    return response.read(), kind
            except HTTPError as error:
                if error.code not in {408, 429, 500, 502, 503, 504} or attempt == 2:
                    raise
                retry_after = error.headers.get('Retry-After', '')
                sleep(max(2 ** (attempt + 1), int(retry_after)) if retry_after.isdecimal() else 2 ** (attempt + 1))
            except OSError:
                if attempt == 2:
                    raise
                sleep(2 ** (attempt + 1))

    def html(self, url):
        return self.read(url, 'text')[0].decode('utf-8')


class Node:
    def __init__(self, tag='', attrs=()):
        self.tag = tag
        self.attrs = dict(attrs)
        self.classes = self.attrs.get('class', '').split()
        self.children = []

    def select(self, tag=None, class_name=None, lang=None):
        for child in self.children:
            if isinstance(child, str):
                continue
            if ((tag is None or child.tag == tag)
                    and (class_name is None or class_name in child.classes)
                    and (lang is None or child.attrs.get('lang') == lang)):
                yield child
            yield from child.select(tag, class_name, lang)

    def first(self, tag=None, class_name=None, lang=None):
        return next(self.select(tag, class_name, lang), Node())

    def raw_text(self):
        if self.tag == 'br':
            return '\n'
        content = ''.join(child if isinstance(child, str) else child.raw_text() for child in self.children)
        return '\n' + content + '\n' if self.tag in PARAGRAPH_TAGS else content

    def text(self, multiline=False):
        return ('\n'.join(' '.join(line.split()) for line in self.raw_text().splitlines() if line.strip())
                if multiline else ' '.join(self.raw_text().split()))


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.stack = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        child = Node(tag, attrs)
        self.stack[-1].children.append(child)
        if tag not in VOID_TAGS:
            self.stack.append(child)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def positive_int(value):
    return int(value) if str(value).isdecimal() else None


def image_record(node, role, source_url):
    src = node.attrs.get('src')
    if not src:
        return None
    src = urljoin(source_url, src)
    if urlsplit(src).hostname != HOST:
        return None
    width = positive_int(node.attrs.get('width'))
    height = positive_int(node.attrs.get('height'))
    variants = {src: width}
    for part in re.split(r',\s+(?=https?://|/)', node.attrs.get('srcset', '')):
        match = re.fullmatch(r'(.+)\s+(\d+)w', part.strip())
        if match:
            variant_url = urljoin(source_url, match[1])
            if urlsplit(variant_url).hostname == HOST:
                variants[variant_url] = int(match[2])

    largest = max(variants, key=lambda url: variants[url] or 0)
    limit = 1500 * width / max(width, height) if width and height else 1500
    suitable = {url: size for url, size in variants.items() if size and size <= limit}
    cache_url = max(suitable, key=suitable.get) if suitable else src
    return {
        'url': largest,
        'cache_url': cache_url,
        'path': None,
        'alt': node.attrs.get('alt') or '',
        'role': role,
        'width': variants[largest],
        'height': round(height * variants[largest] / width) if height and width and variants[largest] else height,
    }


def read_list_page(html, url, year, page):
    match = re.search(r'window\.FWP_JSON\s*=\s*(\{[^\n]+\});', html)
    if not match:
        raise ValueError(f'Missing official pagination data on {url}')
    pager = json.loads(match[1])['preload_data']['settings']['pager']
    if pager['page'] != page:
        raise ValueError(f'Requested page {page}, received {pager["page"]}')

    root = Document(html).root
    seed = root.first(class_name='sdf-pagination').attrs.get('data-sdf-seed')
    rows = []
    for card in root.select(tag='a', class_name='sdf-brand-card'):
        published_year = card.first(class_name='sdf-card-tag-year').text()
        if published_year != str(year):
            raise ValueError(f'Expected {year}, received {published_year} on {url}')
        source_url = urljoin(url, card.attrs['href'])
        slug = urlsplit(source_url).path.rstrip('/').rsplit('/', 1)[-1]
        thumbnail = image_record(card.first(tag='img'), 'listing', source_url)
        rows.append({
            'slug': slug,
            'name_ko': card.first(class_name='sdf-brand-card-name').text(),
            'name_en': card.first(class_name='sdf-brand-card-en').text(),
            'category_ko': card.first(class_name='sdf-card-tag-type').text(),
            'category_en': '',
            'year': year,
            'source_url': source_url,
            'headline_ko': '',
            'headline_en': '',
            'description_ko': '',
            'description_en': '',
            'tags': [],
            'links': [],
            'images': [thumbnail] if thumbnail else [],
        })
    return rows, pager, seed


def read_list(fetcher, source_url, year):
    for attempt in range(3):
        first_rows, pager, seed = read_list_page(fetcher.html(source_url), source_url, year, 1)
        expected = pager['total_rows']
        rows = first_rows.copy()
        for page in range(2, pager['total_pages'] + 1):
            url = source_url + f'&_paged={page}'
            page_rows, next_pager, next_seed = read_list_page(fetcher.html(url), url, year, page)
            if next_seed != seed or next_pager['total_rows'] != expected:
                print('The official list changed during pagination. Retrying.', file=sys.stderr)
                break
            rows.extend(page_rows)
        else:
            unique = len({row['slug'] for row in rows})
            if expected and len(rows) == expected == unique:
                return rows, expected
            print(f'Official list reported {expected} entries, received {len(rows)} ({unique} unique).', file=sys.stderr)
        if attempt < 2:
            sleep(2)
    raise RuntimeError('Could not verify complete official roster; previous data has been kept.')


def published_links(article, source_url):
    links = []
    for item in article.first(class_name='sdf-brand-links').select(tag='li'):
        target = item.first(tag='a').attrs.get('href', '')
        parts = urlsplit(urljoin(source_url, target))
        if not target or parts.scheme not in {'http', 'https'} or not parts.hostname:
            continue
        instagram = parts.hostname == 'instagram.com' or parts.hostname.endswith('.instagram.com')
        kind = 'instagram' if instagram else next((name[3:] for name in item.classes if name.startswith('is-')), 'website')
        query = '' if kind == 'instagram' else urlencode([
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.startswith('utm_')
        ])
        links.append({'kind': kind, 'url': urlunsplit(parts._replace(query=query, fragment=''))})
    return links


def read_details(fetcher, row):
    source_url = row['source_url']
    article = Document(fetcher.html(source_url)).root.first(tag='article', class_name='sdf-exhibitor')
    badges = list(article.first(class_name='sdf-exhibitor-badges').select(tag='li'))
    if len(badges) < 2 or badges[0].first(lang='ko').text() != str(row['year']):
        raise ValueError(f'Invalid exhibitor detail: {source_url}')

    description = article.first(class_name='sdf-exhibitor-description')
    visual = article.first(class_name='sdf-exhibitor-visual')
    visual_image = next((node for node in visual.children if isinstance(node, Node) and node.tag == 'img'), Node())
    role = 'portrait' if 'is-photo' in visual.classes else 'logo'
    gallery = article.first(class_name='sdf-exhibitor-images')
    images = [
        *(image_record(node, 'work', source_url) for node in gallery.select(tag='img')),
        image_record(visual_image, role, source_url),
        *row['images'],
    ]
    unique_images = {}
    for item in images:
        if item and item['url'] not in unique_images:
            unique_images[item['url']] = item

    return {
        **row,
        'name_ko': article.first(class_name='sdf-exhibitor-title-ko').text() or row['name_ko'],
        'name_en': article.first(class_name='sdf-exhibitor-title-en').text() or row['name_en'],
        'category_en': badges[1].first(lang='en').text(),
        'headline_ko': article.first(class_name='sdf-exhibitor-headline', lang='ko').text(),
        'headline_en': article.first(class_name='sdf-exhibitor-headline', lang='en').text(),
        'description_ko': description.first(lang='ko').text(multiline=True),
        'description_en': description.first(lang='en').text(multiline=True),
        'tags': [
            {'ko': tag.first(lang='ko').text().lstrip('#'), 'en': tag.first(lang='en').text().lstrip('#')}
            for tag in article.first(class_name='sdf-exhibitor-tags').select(tag='li')
        ],
        'links': published_links(article, source_url),
        'images': list(unique_images.values()),
    }


def write_atomic(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(body)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save_json(path, payload):
    write_atomic(path, (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def download_image(fetcher, image, directory):
    url = image['cache_url']
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    for extension in IMAGE_EXTENSIONS.values():
        existing = directory / (key + extension)
        if existing.is_file() and existing.stat().st_size:
            return existing
    body, kind = fetcher.read(url, 'image')
    extension = IMAGE_EXTENSIONS.get(kind)
    if not extension:
        raise ValueError(f'Unsupported image type {kind}: {url}')
    target = directory / (key + extension)
    write_atomic(target, body)
    return target


def download_selected(fetcher, pool, rows, directory, image_limit, overrides):
    directory.mkdir(parents=True, exist_ok=True)
    images_by_url = {}
    for row in rows:
        work = [image for image in row['images'] if image['role'] == 'work']
        visual = [image for image in row['images'] if image['role'] in {'logo', 'portrait', 'listing'}][:1]
        limit = overrides.get(row['slug'], image_limit)
        for image in work[:limit] + visual:
            images_by_url.setdefault(image['cache_url'], []).append(image)
    futures = [(url, pool.submit(download_image, fetcher, images[0], directory))
               for url, images in images_by_url.items()]
    failures = 0
    for index, (url, future) in enumerate(futures, start=1):
        try:
            path = future.result()
        except (OSError, ValueError) as error:
            failures += 1
            print(f'{url}: {error}', file=sys.stderr)
        else:
            for image in images_by_url[url]:
                image['path'] = str(path.relative_to(ROOT))
        if index % 25 == 0 or index == len(futures):
            print(f'Images {index}/{len(futures)}', flush=True)
    return failures


def work_image_override(value):
    slug, separator, count = value.partition('=')
    if not slug or not separator or not count.isdecimal():
        raise argparse.ArgumentTypeError('Use a roster slug and image count, e.g. piglab-2=5.')
    return slug, int(count)


def refresh_roster(fetcher, pool, source_url, year, existing):
    rows, expected = read_list(fetcher, source_url, year)
    print(f'Official roster verified: {expected} participants', flush=True)
    rows.sort(key=lambda row: (row['category_ko'], row['name_ko'], row['slug']))
    cached = {
        image['cache_url']: image['path']
        for row in existing.get('exhibitors', [])
        for image in row['images']
        if image.get('path') and (ROOT / image['path']).is_file()
    }
    futures = [pool.submit(read_details, fetcher, row) for row in rows]
    details = []
    for index, future in enumerate(futures, start=1):
        details.append(future.result())
        if index % 25 == 0 or index == len(futures):
            print(f'Profiles {index}/{len(futures)}', flush=True)

    for row in details:
        for image in row['images']:
            image['path'] = cached.get(image['cache_url'])

    return {
        'source_url': source_url,
        'year': year,
        'crawled_at': datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds'),
        'expected_count': expected,
        'categories': dict(Counter(row['category_ko'] for row in details)),
        'exhibitors': details,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--year', type=int, default=2026)
    parser.add_argument('--interval', type=float, default=0.20, help='minimum seconds between requests')
    parser.add_argument('--workers', type=int, default=5)
    parser.add_argument('--work-images', type=int, default=3, help='maximum gallery images to cache per exhibitor')
    parser.add_argument('--work-images-for', action='append', default=[], type=work_image_override, metavar='SLUG=COUNT',
                        help='override the gallery cache limit for one exhibitor; repeat for additional exhibitors')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--no-images', action='store_true', help='refresh metadata while reusing cached image paths')
    mode.add_argument('--images-only', action='store_true', help='cache images from the current saved roster')
    args = parser.parse_args()
    if args.interval < 0.1 or args.work_images < 0 or args.workers < 1:
        parser.error('Provide an interval of at least 0.1, a nonnegative image count and at least one worker.')

    year = args.year
    output = ROOT / 'data' / ('exhibitors.json' if year == 2026 else f'exhibitors-{year}.json')
    source_url = f'{SITE}/exhibitor/?_sdf_year={year}'
    fetcher = Fetcher(args.interval)
    existing = json.loads(output.read_text(encoding='utf-8')) if output.exists() else {}
    if args.images_only and not existing:
        parser.error('Run a roster refresh before using --images-only.')

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        data = existing if args.images_only else refresh_roster(fetcher, pool, source_url, year, existing)
        overrides = dict(args.work_images_for)
        unknown = overrides.keys() - {row['slug'] for row in data['exhibitors']}
        if unknown:
            parser.error('Unknown exhibitor slug: ' + ', '.join(sorted(unknown)))
        if args.no_images or not existing:
            save_json(output, data)
        if not args.no_images:
            failures = download_selected(fetcher, pool, data['exhibitors'], ROOT / 'data' / 'official-images',
                                         args.work_images, overrides)
            data['image_download_failures'] = failures
            save_json(output, data)
            if failures:
                print(f'{failures} official image downloads failed and can be retried.', file=sys.stderr)
                return 1
    print(f'Wrote {output.relative_to(ROOT)}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
