#!/usr/bin/env python3
"""Refresh the 2026 off-site Seoul Design Spot catalog from the official heyPOP map."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

from crawl import Document, Fetcher, Node, download_image, save_json


ROOT = Path(__file__).resolve().parents[1]
PROGRAM_URL = 'https://seoul.designfestival.co.kr/sdf/spot/'
SOURCE_URL = 'https://p.heypop.kr/curation/ys2enj'
PLACE_PREFIX = '2026 SEOUL DESIGN SPOT : '
EXPECTED_COUNT = 40
CATEGORIES = {
    'Space': '감각적인 공간 구조와 인테리어를 경험하는 공간',
    'Product': '손끝으로 느껴지는 오브제의 가치와 쓰임을 만나는 공간',
    'Brand': '브랜드의 이야기와 고유한 세계관을 입체적으로 마주하는 공간',
    'Experience': '다채로운 콘텐츠로 오감을 자극하고 몰입을 선사하는 공간',
    'Local': '지역의 정체성과 로컬 문화를 담아낸 공간',
}
CATEGORY_LINE = re.compile(r'\|\s*(' + '|'.join(CATEGORIES) + r')\s*\|\s*')


def images_for(card):
    seen = set()
    for node in card.select(tag='img'):
        srcset = node.attrs.get('srcset') or ''
        preferred = next((part.split()[0] for part in srcset.split(', ') if part.endswith('1080w')), None)
        if preferred:
            cache_url = urljoin(SOURCE_URL, preferred)
            original = parse_qs(urlsplit(cache_url).query).get('url', [cache_url])[0]
            if original in seen:
                continue
            seen.add(original)
            yield {'url': original, 'cache_url': cache_url, 'path': None, 'alt': node.attrs.get('alt', '')}


def read_place(card, number):
    name = card.first(tag='h3').text()
    if not name.startswith(PLACE_PREFIX):
        raise ValueError(f'Unexpected spot heading "{name}"')
    name = name.removeprefix(PLACE_PREFIX)
    section = card.first(tag='p', class_name='whitespace-pre-wrap').raw_text()
    category_match = CATEGORY_LINE.search(section)
    if category_match is None:
        raise ValueError(f'Missing spot category for {name}')
    category = category_match[1]
    description = section[category_match.end():].removeprefix(CATEGORIES[category]).strip()
    # The address block places its title immediately before its full address.
    address = ''
    for block in card.select(tag='div'):
        elements = [node for node in block.children if isinstance(node, Node)]
        if len(elements) >= 2 and elements[0].tag == 'h4' and elements[0].text() == '주소':
            address = elements[1].text()
            break
    map_links = {
        urlsplit(link.attrs.get('href', '')).hostname: link.attrs.get('href', '')
        for link in card.select(tag='a')
    }
    map_url = map_links.get('map.kakao.com', '')
    images = list(images_for(card))
    if not all([name, address, description, map_url, images]):
        raise ValueError(f'Incomplete spot data for {name}')
    return {
        'number': number,
        'name_ko': name,
        'address': address,
        'category': category,
        'description_ko': description,
        'source_url': SOURCE_URL,
        'map_url': map_url,
        'naver_map_url': map_links.get('map.naver.com', ''),
        'images': images,
    }


def read_spots(html):
    root = Document(html).root
    if '2026 SEOUL DESIGN SPOT' not in root.first(tag='h1').text():
        raise ValueError('Expected the 2026 heyPOP collection')
    spot_list = root.first(class_name='space-y-16')
    cards = [node for node in spot_list.children if isinstance(node, Node) and node.first(tag='h3').tag]
    spots = [read_place(card, number) for number, card in enumerate(cards, start=1)]
    if not (len(spots) == len({spot['name_ko'] for spot in spots})
            == len({spot['map_url'] for spot in spots}) == EXPECTED_COUNT):
        raise ValueError(f'Expected {EXPECTED_COUNT} distinct spots, received {len(spots)}')
    return spots


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--no-images', action='store_true', help='refresh metadata and keep already cached photos')
    mode.add_argument('--images-only', action='store_true', help='cache photos from the saved map data')
    parser.add_argument('--images-per-spot', type=int, default=3, help='maximum photos to cache per location')
    args = parser.parse_args()
    output = ROOT / 'data' / 'seoul-design-spots.json'
    directory = ROOT / 'data' / 'spot-images'
    if args.images_per_spot < 1:
        parser.error('Cache at least one photo per location.')
    if args.images_only and not output.exists():
        parser.error('Refresh the map roster before using --images-only.')
    fetcher = Fetcher(interval=0.22, host=urlsplit(SOURCE_URL).hostname)
    if args.images_only:
        data = json.loads(output.read_text(encoding='utf-8'))
        spots = data['spots']
    else:
        spots = read_spots(fetcher.html(SOURCE_URL))
        data = {
            'source_url': SOURCE_URL,
            'program_url': PROGRAM_URL,
            'crawled_at': datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds'),
            'year': 2026,
            'period': {'from': '2026-11-23', 'to': '2026-11-29'},
            'expected_count': EXPECTED_COUNT,
            'categories': dict(Counter(spot['category'] for spot in spots)),
            'spots': spots,
        }
    if directory.is_dir():
        stored = {path.stem: path for path in directory.iterdir() if path.is_file() and path.stat().st_size}
        for spot in spots:
            for image in spot['images']:
                key = sha256(image['cache_url'].encode()).hexdigest()[:16]
                image['path'] = str(stored[key].relative_to(ROOT)) if key in stored else None

    if not output.exists() or args.no_images:
        save_json(output, data)
    print(f'Loaded {len(spots)} Seoul Design Spots.', flush=True)

    failures = 0
    if not args.no_images:
        selected = [image for spot in spots for image in spot['images'][:args.images_per_spot]]
        directory.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=5) as pool:
            work = [(image, pool.submit(download_image, fetcher, image, directory)) for image in selected if not image.get('path')]
            for image, task in work:
                try:
                    shot = task.result()
                except (OSError, ValueError) as error:
                    failures += 1
                    print(f'{image["alt"]}: {error}', file=sys.stderr)
                else:
                    image['path'] = str(shot.relative_to(ROOT))
        data['image_download_failures'] = failures
        save_json(output, data)
        print(f'Cached {len(selected) - failures}/{len(selected)} selected photos.', flush=True)
    return bool(failures)


if __name__ == '__main__':
    sys.exit(main())
