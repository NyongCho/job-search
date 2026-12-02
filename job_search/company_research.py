"""Store verified, dated Jobplanet observations indexed by explicit employer aliases."""

import argparse
import json
import logging
import math
import os
import re
import tempfile
import threading
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


def _name(value):
    return ' '.join(value.split()).casefold()


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('Invalid research date')
    return value


def _profile_id(url):
    parsed = urlsplit(url)
    match = re.fullmatch(r'/companies/([0-9]+)/reviews/[^/]+', parsed.path)
    if (parsed.scheme != 'https' or parsed.netloc != 'www.jobplanet.co.kr' or not match
            or parsed.query or parsed.fragment or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError('Expected a direct HTTPS Jobplanet review URL')
    return match[1]


def _score(value):
    return type(value) in (int, float) and 1 <= value <= 5 and math.isfinite(value)


def _index(data):
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('companies'), list):
        raise ValueError('Unsupported company research schema')
    checked_on = _date(data.get('checked_on'))
    index, keys, profiles = {}, set(), set()
    for record in data['companies']:
        if not isinstance(record, dict):
            raise ValueError('Expected a company research record')
        key, status = record.get('key'), record.get('status')
        if not isinstance(key, str) or not key.strip() or key in keys or status not in ('reviewed', 'no_reviews', 'unmatched'):
            raise ValueError('Invalid company key or research status')
        keys.add(key)
        entry = {'pros': '', 'cons': '', 'caveat': '', 'benefits_rating': None, 'work_life_rating': None,
                 'latest_review_month': None, **record, 'checked_on': _date(record.get('checked_on', checked_on))}
        if not isinstance(entry.get('name'), str) or not entry['name'].strip():
            raise ValueError('Invalid company name')
        if any(not isinstance(entry[field], str) for field in ('pros', 'cons', 'caveat')):
            raise ValueError('Invalid company research text')
        count, rating = entry.get('review_count'), entry.get('rating')
        subratings = [entry['benefits_rating'], entry['work_life_rating']]
        if status == 'reviewed':
            if type(count) is not int or count < 1 or not _score(rating) or any(
                score is not None and not _score(score) for score in subratings
            ):
                raise ValueError('Reviewed companies require a count and valid ratings')
        elif any(score is not None for score in (rating, *subratings)) or (
            status == 'no_reviews' and (type(count) is not int or count != 0)
        ) or (status == 'unmatched' and count is not None):
            raise ValueError('Missing research must not have a numeric rating')
        url = entry.get('jobplanet_url')
        if status == 'unmatched':
            if url is not None:
                raise ValueError('Unmatched companies must not link to a different company')
        else:
            profile = _profile_id(url) if isinstance(url, str) else None
            if not profile or profile in profiles:
                raise ValueError('Each matched company requires a distinct Jobplanet profile')
            profiles.add(profile)
        month = entry['latest_review_month']
        if month is not None:
            if not isinstance(month, str):
                raise ValueError('Invalid latest review month')
            _date(month + '-01')
        aliases = entry.get('aliases')
        if not isinstance(aliases, list) or not aliases:
            raise ValueError('Explicit company aliases are required')
        for alias in aliases:
            if not isinstance(alias, str) or not alias.strip():
                raise ValueError('Invalid company alias')
            normalized = _name(alias)
            if normalized in index and index[normalized]['key'] != key:
                raise ValueError('Ambiguous company alias')
            index[normalized] = entry
    return index


def load_research(path: Path) -> dict:
    try:
        return _index(json.loads(Path(path).read_text(encoding='utf-8')))
    except FileNotFoundError:
        return {}


class ResearchCache:
    """Keep serving the last verified snapshot when the private file is unavailable."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.revision = None
        self.index = {}

    def current(self):
        with self.lock:
            try:
                with self.path.open(encoding='utf-8') as source:
                    stat = os.fstat(source.fileno())
                    revision = (stat.st_ino, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)
                    if revision != self.revision:
                        try:
                            self.index = _index(json.load(source))
                        except (ValueError, RecursionError):
                            logging.warning('Invalid company research file; retaining previous snapshot')
                        self.revision = revision
            except OSError:
                pass
            return self.index


def lookup_research(index: dict, company: str):
    return index.get(_name(company))


def import_research(path, updates):
    import fcntl

    incoming = {entry['key']: entry for entry in _index(updates).values()}
    path = Path(path).resolve()  # Release directories link to the shared private file.
    with path.with_name(path.name + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            data = {'schema_version': 1, 'checked_on': updates['checked_on'], 'companies': []}
        current = {entry['key']: entry for entry in _index(data).values()}
        for key, entry in incoming.items():
            previous = current.get(key)
            if previous:
                if previous['checked_on'] > entry['checked_on']:
                    raise ValueError('An older observation cannot replace a newer observation')
                old_url, new_url = previous.get('jobplanet_url'), entry.get('jobplanet_url')
                if old_url and (not new_url or _profile_id(old_url) != _profile_id(new_url)):
                    raise ValueError('An existing observation must keep its verified company identity')
                entry['aliases'] = list(dict.fromkeys(previous['aliases'] + entry['aliases']))
            current[key] = entry
        merged = {**data, 'companies': list(current.values())}
        _index(merged)  # Validate all aliases and profile IDs before publishing the batch.
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
            temp = Path(output.name)
            try:
                json.dump(merged, output, ensure_ascii=False, indent=2)
                output.write('\n')
                output.flush()
                os.fsync(output.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
    return len(incoming)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, required=True, help='Private dashboard research file')
    parser.add_argument('--import-file', type=Path, required=True, help='Verified observations in schema version 1')
    args = parser.parse_args()
    try:
        count = import_research(args.store, json.loads(args.import_file.read_text(encoding='utf-8-sig')))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Imported {count} verified company observations.')


if __name__ == '__main__':
    main()
