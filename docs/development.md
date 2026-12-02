# 개발과 유지보수

## 코드 찾기

| 파일 | 역할 |
| --- | --- |
| `job_search/collect_jobs.py`, `evidence.py` | 공고 수집, 본문 추출, 검토 결과와 전달 대기열 |
| `job_search/dashboard.py`, `dashboard_store.py` | Flask 라우트, 공고 조회, 개인 지원 상태 |
| `job_search/job_availability.py`, `refresh_job_availability.py` | 마감일 판정과 출처 재조회 |
| `job_search/import_profile_applications.py` | 기존 지원 자료 가져오기 |
| `job_search/run_job_backfill.py` | 기간별 일괄 검토 |
| `job_search/templates/`, `static/` | 웹 화면과 스타일·동작 |
| `scripts/hermes_collect.py` | 기존 Hermes에 설치하는 프리런 |
| `skills/job-search-pipeline/assets/` | 스킬만 복사해도 쓸 수 있는 수집용 런타임 |

앱은 저장소 루트에서 `python -m job_search.<모듈>`로 실행합니다. 패키지 내부 파일을 직접 `python job_search/collect_jobs.py`로 실행하지 않습니다. `scripts/hermes_collect.py`는 Hermes에 설치할 수 있는 독립 실행 스크립트입니다.

## 검증

```sh
make test
make test-live

# 필요한 Python 테스트만 실행
.venv-dashboard/bin/python -m unittest tests.test_job_availability -v
```

`make test`는 외부 접속 없이 Python 테스트와 Node.js 테스트를 실행합니다. `make test-live`는 별도 `tests/integration/`의 실제 RSS 검사를 실행합니다. 테스트는 임시 DB를 사용하며 운영 데이터로 저장 동작을 시험하지 않습니다.

목록 새로고침은 인증된 Flask 요청으로 측정했다. 17행짜리 합성 공고 3,000개 중 2,400개가 검색에 맞았고, 2페이지에서 누른 첫 접수는 5회 중앙값 200ms와 SQL 26회였다. 실행 중 같은 조건으로 다시 누르면 189ms와 SQL 20회였다. 33건 중 미평가 3건만 제출하고 재클릭과 다음 정기 전달을 검증하는 회귀 테스트는 `tests/test_refresh_integration.py`에 있다. [실제 Hermes 평가 품질과 사용량](fit-batch-comparison.md)

수집 스킬 번들은 앱 패키지와 독립적인 배포 단위입니다. 번들 코드를 바꿀 때는 `assets/runtime-manifest.json`도 갱신하고 `tests.test_job_search_skill`로 복사·설정·실행을 검증합니다.

## 확인한 기업 평점 반영

잡플래닛 기업 리뷰 페이지에서 공고의 고용주와 기업 프로필이 일치하는지 확인한 뒤, 조사일과 확인한 수치를 비공개 JSON 파일에 기록합니다. 아래는 입력 형식 예시입니다.

```json
{
  "schema_version": 1,
  "checked_on": "2026-01-15",
  "companies": [{
    "key": "example",
    "name": "예시 기업",
    "aliases": ["예시 기업"],
    "status": "reviewed",
    "rating": 3.5,
    "review_count": 12,
    "jobplanet_url": "https://www.jobplanet.co.kr/companies/123/reviews/example"
  }]
}
```

`aliases`에는 같은 기업으로 확인한 공고의 기업명을 넣습니다. 기존 기업을 갱신할 때는 같은 `key`와 프로필 ID를 사용합니다. `benefits_rating`, `work_life_rating`, `pros`, `cons`는 그 조사일에 확인한 항목만 입력합니다. 기업마다 조사일이 다르면 해당 기업에 `checked_on`을 지정할 수 있습니다.

```sh
cd ~/job_search/current
.venv-dashboard/bin/python -m job_search.company_research \
  --store ~/job_search/company_research.json --import-file ~/verified-companies.json
```

가져오기는 기업별 관측값을 교체하고 기존 별칭과 다른 기업의 조사 기록을 보존합니다. 목록이나 상세 화면을 새로고침하면 반영한 자료를 볼 수 있습니다. 프로필이 미확인인 기업은 상세 화면의 기업 검색 링크로 확인할 수 있습니다.

## Git과 배포

브랜치 이름과 커밋·PR 작성법은 [브랜치·커밋·PR 작성 규칙](git-conventions.md)에 정리했습니다.

기능별 브랜치에서 수정 → 테스트 → 검토 → 병합 순서로 작업합니다. [자동 배포](deployment.md)를 설정하고 `DEPLOY_ENABLED=true`로 켜면 `main` push의 테스트가 통과한 뒤 서버에 배포합니다. 데이터와 서버별 설정은 Git에서 제외하고 서버에 보존·백업합니다.

### 기존 단일 폴더 설치에서 이동

이번 구조 변경은 파일 위치와 실행 경로를 바꿉니다. 운영 중인 기존 설치에는 코드만 덮어쓰지 말고 다음 항목을 함께 변경합니다.

| 이전 | 현재 |
| --- | --- |
| `python3 collect_jobs.py ...` | `python3 -m job_search.collect_jobs ...` |
| `python3 run_job_backfill.py` | `python3 -m job_search.run_job_backfill` |
| `python3 refresh_job_availability.py` | `python3 -m job_search.refresh_job_availability` |
| `python3 import_profile_applications.py ...` | `python3 -m job_search.import_profile_applications ...` |
| `python3 prototype_job_evidence.py ID` | `python3 -m job_search.evidence ID` |
| `dashboard:create_production_app` | `job_search.dashboard:create_production_app` |
| `hermes_collect.py` | `scripts/hermes_collect.py` |
| `requirements-dashboard.txt` | `requirements.txt` |

DB·`deployment.json`·개인 프롬프트는 기존 루트에 유지합니다. 진행 중인 Hermes 실행이 없는 시점에 프리런을 교체하고, `hermes_job_prompt.txt` 안의 수집기 명령과 Hermes에 저장된 작업 프롬프트를 함께 갱신합니다. systemd 단위도 새 버전으로 설치한 뒤 daemon-reload와 웹 서비스 재시작이 필요합니다. 실행 위치는 프로젝트 루트여야 합니다.

새 버전을 별도 경로에서 검증하고 SQLite 백업을 만든 다음 적용합니다. 자동 배포를 사용하는 서버는 최초 전환 후 `current` 경로를 통해 새 버전을 적용합니다.
