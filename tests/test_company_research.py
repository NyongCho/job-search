import json
import sqlite3
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from html.parser import HTMLParser

from job_search import dashboard, company_research
from tests.test_collect_jobs import posting
from job_search import collect_jobs


def observation(key='example', name='Example Company', profile=123):
    return {'key': key, 'name': name, 'aliases': [name], 'status': 'reviewed', 'rating': 3.5,
            'review_count': 12, 'jobplanet_url': f'https://www.jobplanet.co.kr/companies/{profile}/reviews/example'}


def batch(*records, checked_on='2026-01-15'):
    return {'schema_version': 1, 'checked_on': checked_on, 'companies': list(records)}


class Links(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.urls = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.urls.append(urlsplit(dict(attrs)['href']))


class CompanyResearchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.research = self.root / 'research.json'

    def client(self, company='Example Company'):
        source = self.root / 'jobs.sqlite'
        item = posting(1)
        item['title']['rendered'] = company + '｜Engineer'
        collect_jobs.collect(source, lambda _: ([item], 1))
        with sqlite3.connect(source) as db:
            db.execute("UPDATE posts SET decision='recommend',reason='Engineer',reviewed_at='2026-01-01'")
        return dashboard.create_app({'TESTING': True, 'DEV_MODE': True, 'BASE_URL': 'http://localhost',
                                     'SECRET_KEY': 'x' * 40, 'JOBS_DB': source,
                                     'STATE_DB': self.root / 'state.sqlite', 'COMPANY_RESEARCH': self.research}).test_client()

    def test_recommended_list_and_open_detail_use_updated_verified_observation(self):
        client = self.client()
        self.assertIn('잡플래닛 평점 미확인', client.get('/').get_data(as_text=True))
        self.research.write_text(json.dumps(batch(observation())))
        snapshot = client.get('/jobs/1', headers={'X-Dashboard-Snapshot': '1'}).get_data(as_text=True)
        listing, detail = snapshot.split('<article id="job-detail"', 1)
        self.assertIn('잡플래닛 3.5', listing)
        self.assertIn('리뷰 12건', listing)
        self.assertIn('리뷰 12건', detail)
        self.assertIn('datetime="2026-01-15"', detail)
        self.assertIn('/companies/123/reviews/example', detail)
        for absent in ('복지·급여', '워라밸', '긍정적인 의견', '아쉬운 의견'):
            self.assertNotIn(absent, detail)
        for invalid in ('{', json.dumps(batch({'name': 'broken'})), '[]'):
            self.research.write_text(invalid)
            self.assertIn('잡플래닛 3.5', client.get('/').get_data(as_text=True))
        self.research.unlink()
        self.assertIn('잡플래닛 3.5', client.get('/').get_data(as_text=True))
        self.research.write_text(json.dumps(batch({**observation(), 'rating': 3.8})))
        self.assertIn('잡플래닛 3.8', client.get('/').get_data(as_text=True))

    def test_unconfirmed_company_can_be_searched_by_full_name_without_borrowing_a_rating(self):
        self.research.write_text(json.dumps(batch({**observation(), 'benefits_rating': 3.1, 'work_life_rating': 3.2,
                                                  'pros': '', 'cons': '', 'caveat': '', 'latest_review_month': None})))
        full_name = 'Example Company & Lab'
        client = self.client(full_name.replace('&', '&amp;'))
        listing, detail = client.get('/jobs/1').get_data(as_text=True).split('<article id="job-detail"', 1)
        self.assertIn('잡플래닛 평점 미확인', listing)
        self.assertNotIn('잡플래닛 3.5', listing)
        urls = [url for url in Links(detail).urls if url.hostname == 'www.jobplanet.co.kr']
        self.assertEqual(len(urls), 1)
        self.assertIn([full_name], parse_qs(urls[0].query).values())

    def run_import(self, records, *, checked_on='2026-02-01'):
        source = self.root / 'import.json'
        source.write_text(json.dumps(batch(*records, checked_on=checked_on)))
        return subprocess.run([sys.executable, '-m', 'job_search.company_research',
                               '--store', str(self.research), '--import-file', str(source)], capture_output=True, text=True)

    def test_import_keeps_untouched_dates_and_explicit_aliases(self):
        old = {**observation(), 'aliases': ['Example Co.', 'Example Company'], 'benefits_rating': 3.0,
               'work_life_rating': 3.3, 'pros': 'old summary', 'cons': '', 'caveat': '', 'latest_review_month': None}
        other = {**old, **observation('other', 'Other', 456)}
        self.research.write_text(json.dumps(batch(old, other)))
        result = self.run_import([{**observation(), 'rating': 4.4}, observation('third', 'Third', 789)])
        self.assertEqual(result.returncode, 0, result.stderr)
        index = company_research.load_research(self.research)
        self.assertEqual(index['example co.']['rating'], 4.4)
        self.assertEqual(index['example company']['checked_on'], '2026-02-01')
        self.assertEqual(index['other']['checked_on'], '2026-01-15')
        self.assertEqual(index['third']['checked_on'], '2026-02-01')

    def test_import_rejects_stale_ambiguous_or_invalid_batch_before_replacing_any_data(self):
        self.assertEqual(self.run_import([observation()]).returncode, 0)
        self.assertTrue(self.research.exists(), 'Import did not create a snapshot')
        before = self.research.read_bytes()
        for record, date in [
            ({**observation(), 'rating': 4.0}, '2026-01-01'),
            ({**observation(), 'rating': 5.1}, '2026-03-01'),
            (observation('other', 'Example Company', 456), '2026-03-01'),
            (observation('other', 'Different employer', 123), '2026-03-01'),
            (observation(profile=456), '2026-03-01'),
            ({**observation(), 'status': 'unmatched', 'review_count': None,
              'rating': None, 'jobplanet_url': None}, '2026-03-01'),
            ({**observation(), 'jobplanet_url': 'https://example.net/companies/123/reviews/example'}, '2026-03-01'),
        ]:
            with self.subTest(record=record, date=date):
                result = self.run_import([observation('third', 'Third', 789), record], checked_on=date)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.research.read_bytes(), before)

    def test_concurrent_imports_preserve_each_company(self):
        from concurrent.futures import ThreadPoolExecutor

        def publish(number):
            name = f'Company {number}'
            source = self.root / f'{number}.json'
            source.write_text(json.dumps(batch(observation(str(number), name, number))))
            subprocess.run([sys.executable, '-m', 'job_search.company_research', '--store', str(self.research),
                            '--import-file', str(source)], check=True, capture_output=True)

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(publish, range(1, 6)))
        self.assertEqual(set(company_research.load_research(self.research)),
                         {f'company {n}' for n in range(1, 6)})

    def test_optional_private_research_renders_without_publishing_dataset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, state = root / 'jobs.sqlite', root / 'state.sqlite'
            item = posting(1)
            item['title']['rendered'] = 'Example Company｜Engineer'
            collect_jobs.collect(source, lambda _: ([item], 1))
            research = root / 'research.json'
            record = {'key': 'example', 'name': 'Example Company', 'aliases': ['Example Company'],
                      'status': 'reviewed', 'rating': 3.5, 'benefits_rating': 3.0,
                      'work_life_rating': 4.0, 'review_count': 2, 'pros': 'Example benefit',
                      'cons': 'Example limitation', 'caveat': 'Small sample',
                      'jobplanet_url': 'https://www.jobplanet.co.kr/companies/123/reviews/example',
                      'latest_review_month': '2026-01'}
            research.write_text(json.dumps({'schema_version': 1, 'checked_on': '2026-01-15',
                                             'companies': [record]}))
            config = {'TESTING': True, 'JOBS_DB': source, 'STATE_DB': state, 'DEV_MODE': True,
                      'BASE_URL': 'http://localhost', 'SECRET_KEY': 'x' * 40,
                      'COMPANY_RESEARCH': research}
            app = dashboard.create_app(config)
            body = app.test_client().get('/jobs/1').get_data(as_text=True)
            self.assertIn('Example benefit', body)
            self.assertIn('표본 적음', body)
            self.assertIn('/companies/123/reviews/example', body)
            index = company_research.load_research(research)
            self.assertIsNone(company_research.lookup_research(index, 'Example Company Cloud'))
            research.unlink()
            app = dashboard.create_app(config)
            response = app.test_client().get('/jobs/1')
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('Example benefit', response.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
