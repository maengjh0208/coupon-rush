# PROJECT.md

## 개요

FastAPI 기반 선착순 쿠폰 발급 시스템. 동시성 제어 방식을 단계적으로 적용하고 부하 테스트로 수치화해 비교한다.

## 스택

- FastAPI (async), uvicorn
- Python 3.14, uv
- PostgreSQL 18, SQLAlchemy 2.1 async Core (테이블도 Core `Table`로 정의) + asyncpg
- Redis 8 (3단계부터, 문제 7). 개발은 DB 0, 테스트는 DB 1 (`REDIS_URL`, `TEST_REDIS_URL`)
- Docker Compose: 컨테이너별 `cpus`, `mem_limit`로 자원 고정
- k6: 호스트에서 실행

## 도메인 규칙

- 쿠폰마다 총 재고(`total_quantity`)와 시작 시각(`starts_at`)이 있다.
- 시작 시각 이전에는 발급하지 않는다.
- 한 사용자는 쿠폰 하나당 한 장만 받을 수 있다.
- 사용자 인증은 하지 않는다. `user_id`는 요청 바디로 받는다.

## API

| 메서드 | 경로 | 응답 |
|---|---|---|
| POST | `/coupons/{id}/issue` 바디 `{user_id}` | 202 접수 / 404 쿠폰 없음 / 409 + `code`(`NOT_STARTED`, `SOLD_OUT`, `ALREADY_ISSUED`) |
| GET | `/users/{user_id}/coupons/{coupon_id}/issue-request` | 200 `{status}` (`pending`, `issued`, `sold_out`) / 404 `ISSUE_REQUEST_NOT_FOUND` |

202는 "발급됨"이 아니라 "접수됨"이다. 발급 여부는 워커가 처리한 뒤 정해지고, 클라이언트는 GET으로 상태를 확인한다 ([22](docs/specs_plans/22-hot-row-winners.md)).

쿠폰 생성 API는 두지 않는다. 측정마다 초기화·시드 스크립트로 데이터를 준비한다.

## 데이터 모델

```
coupon(id, name, total_quantity, issued_quantity, starts_at)
coupon_issue(id, coupon_id, user_id, issued_at)
issue_request(id, coupon_id, user_id, status, created_at)   status: pending → issued | sold_out

Redis
coupon:{id}:stock    남은 재고 (redis_stock_key())
```

`coupon_issue(coupon_id, user_id)`와 `issue_request(coupon_id, user_id)` UNIQUE 제약으로 중복을 막는다 (문제 5). `issue_request`에는 `status = 'pending'` partial index가 있어서 워커가 pending을 빠르게 찾는다 (문제 22).

발급은 두 단계로 나뉜다 (문제 22).

- **POST (접수)**: Redis 재고 GET으로 빠른 거절 → 쿠폰 조회(`starts_at <= now()`, 없으면 404, 시작 전이면 409 `NOT_STARTED`, 문제 15) → 재고 키가 없으면 DB의 접수 건수로 `SET NX` (문제 23) → 중복 EXISTS → DECR → `issue_request` INSERT(pending). `reserve_stock()`은 DECR과, 블록 안에서 예외가 났을 때의 INCR 되돌리기를 묶는다.
- **워커 (발급)**: `worker.py`가 pending을 id 순으로 최대 `BATCH_SIZE`건 가져와 쿠폰별로 묶는다. 쿠폰 row를 `SELECT ... FOR NO KEY UPDATE`로 잠그고 남은 재고만큼 앞에서부터 issued, 나머지는 sold_out으로 처리한다. **수량의 최종 방어선은 이 잠금 SELECT다.** Redis는 빠른 거절용이다 (문제 7, 8). 락 모드를 `FOR NO KEY UPDATE`로 둔 이유는 POST INSERT의 FK 검사(KEY SHARE)를 막지 않기 위해서다. 쿠폰 UPDATE를 `coupon_issue` INSERT보다 먼저 하는 이유는 FK의 KEY SHARE 경합 때문이다 (07 A).

에러 응답은 `AppError` 서브클래스의 클래스 속성(`status_code`, `code`)과 핸들러 하나로 만든다.

## 발급 거절과 트랜잭션

거절(409)은 `IssueRejected(code)`, 없는 쿠폰(404)은 `CouponNotFound`를 raise하고 exception handler가 `{"code": ...}` 응답으로 바꾼다. 발급 로직은 HTTP를 모른다. 요청 트랜잭션(`get_conn`의 `engine.begin()`)은 정상 return이면 COMMIT, 예외면 ROLLBACK이므로, 쓰기 이후의 거절도 반드시 예외로 빠져나간다.

## 동시성 방식의 발전

방식을 나란히 두고 전환하지 않는다. 단계마다 이전 방식을 더 나은 방식으로 **대체**하고, 같은 bench 조건에서 이전 단계 결과와 비교한다. 이전 방식은 그 커밋 해시로 재현한다 (결과 폴더 이름에 해시가 있다).

## 프로젝트 구조 · 빌드 · 실행

```
src/coupon_rush/main.py     FastAPI 앱, lifespan(엔진, Redis), get_conn, get_redis, reserve_stock, 엔드포인트
src/coupon_rush/tables.py   SQLAlchemy Core 테이블 정의 (metadata)
src/coupon_rush/worker.py   발급 워커: process_pending(배치 처리) + 폴링 루프 (compose 서비스 worker)
tests/conftest.py           테스트 엔진(drop/create_all), redis(DB 1, flushdb), client(TRUNCATE + get_conn/get_redis override), create_coupon(DB row + Redis 재고 seed)
scripts/reset_db.py         개발 DB 초기화 + 쿠폰 1개 시드
experiments/                개념 확인용 일회성 실험 스크립트
docker/postgres/init/       최초 볼륨 생성 시 실행되는 SQL (테스트 DB 생성)
```

모든 명령은 컨테이너 안에서 실행한다. venv는 이미지의 `/opt/venv`에 있다.

```bash
docker compose up -d --build                         # 의존성(pyproject/uv.lock) 변경 시 --build 필수
docker compose exec app python scripts/reset_db.py   # 개발 DB 초기화·시드 (데이터 전부 삭제)
make pytest                                          # 테스트 (coupon_rush_test DB 사용, 앱 컨테이너가 떠 있어야 함)
make pytest ARGS="-s -k not_found"                   # print 보기 + 일부만
curl -i -X POST localhost:8000/coupons/1/issue -H 'Content-Type: application/json' -d '{"user_id": 7}'
```

- 앱은 `uvicorn --reload`로 뜬다. 부하 측정은 `docker-compose.bench.yaml`(reload 없음, CPU·메모리 고정)로 한다.

### 부하 측정

```bash
git status                                   # 측정 전 커밋 (결과 폴더 이름에 커밋 해시가 들어감)
./scripts/bench.sh                           # RATE 100/300/500/700/1000 × 3회, 결과는 bench-results/
RATES="500" RUNS=1 ./scripts/bench.sh        # 일부만 빠르게
```

측정 조건과 기준선은 `docs/specs_plans/03-load-test-environment.md`.
- `docker/postgres/init/`은 빈 볼륨에서만 실행된다. 바꿨으면 `docker compose down -v`.

## 문서

- `docs/problems.md`: 해결할 문제 목록과 상태
- `docs/specs_plans/`: 해결한 문제별 요구사항 상세·구현 계획·결정·측정 결과
