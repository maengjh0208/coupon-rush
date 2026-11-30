# coupon-rush

선착순 쿠폰 발급 시스템이다. 작게 시작해서, 부하 테스트로 문제를 찾을 때마다 한 단계씩 개선한다.

FastAPI (async) · PostgreSQL 18 · Redis 8 · Docker Compose · k6

- 구조, 실행 방법, 규칙: [PROJECT.md](PROJECT.md)
- 문제 목록과 상태: [docs/problems.md](docs/problems.md)
- 문제별 결정과 측정 기록: [docs/specs_plans/](docs/specs_plans/)

## 현재 구조

```mermaid
flowchart LR
    client["클라이언트 (k6)"] --> app["FastAPI<br/>uvicorn 워커 2"]
    app -- "재고: GET · DECR · SET NX" --> redis[("Redis<br/>coupon:{id}:stock")]
    app -- "쿠폰 조회 · 조건부 UPDATE · INSERT" --> pg[("PostgreSQL<br/>coupon · coupon_issue")]
```

Redis는 **빠른 거절**만 하고, 수량과 중복의 **최종 판단**은 PostgreSQL이 한다. Redis 값이 틀려도 초과 발급은 생기지 않는다.

### 발급 요청 흐름 (`POST /coupons/{id}/issue`)

```mermaid
flowchart TD
    start([요청]) --> get{"Redis GET stock<br/>0 이하?"}
    get -- 예 --> soldout1["409 SOLD_OUT"]
    get -- "아니오 / 키 없음" --> sel{"SELECT coupon"}
    sel -- 없음 --> nf["404 COUPON_NOT_FOUND"]
    sel -- 시작 전 --> ns["409 NOT_STARTED"]
    sel -- "발급 가능" --> refill["키가 없었으면<br/>DB 기준으로 SET NX"]
    refill --> ex{"EXISTS 발급 내역?"}
    ex -- 있음 --> dup1["409 ALREADY_ISSUED"]
    ex -- 없음 --> decr{"Redis DECR<br/>0 미만?"}
    decr -- "예 (INCR로 되돌림)" --> soldout2["409 SOLD_OUT"]
    decr -- 아니오 --> upd{"UPDATE coupon<br/>WHERE issued #lt; total"}
    upd -- "0행 (Redis 보상 안 함)" --> soldout3["409 SOLD_OUT"]
    upd -- 1행 --> ins{"INSERT coupon_issue"}
    ins -- "UNIQUE 위반 (INCR로 되돌림)" --> dup2["409 ALREADY_ISSUED"]
    ins -- 성공 --> ok["COMMIT · 201"]

    classDef fast fill:#e8f1ff,stroke:#4a7bd0
    classDef final fill:#fff1e0,stroke:#d08a2a
    class get,ex,decr fast
    class upd,ins final
```

파란색은 빠른 거절(틀려도 정합성에 영향 없음), 주황색은 최종 방어선(DB 조건부 UPDATE와 UNIQUE 제약)이다. UPDATE를 INSERT보다 먼저 하는 이유는 FK 검사의 락 경합 때문이다 ([07](docs/specs_plans/07-hot-row.md)).

## 보장하는 것과 알려진 한계

보장:

- Redis 값을 잃거나 과거로 돌아가도 초과 발급은 0이다 ([08](docs/specs_plans/08-redis-db-divergence.md))
- 한 사용자는 쿠폰당 한 장만 받는다. 동시 요청은 UNIQUE 제약이 막는다 ([05](docs/specs_plans/05-duplicate-issue-unique.md))

알려진 한계:

- Redis가 재시작된 직후 첫 요청은 500으로 실패한다. 고치지 않기로 했다. 재시도하면 재고가 이중 차감될 위험이 있다 ([21](docs/specs_plans/21-redis-restart-stale-connection.md))
- GET과 DECR 사이에 Redis 키가 사라지면 재고 키가 0으로 굳어서 판매가 멈춘다. 틈이 아주 짧아서 막지 않았다. 막으려면 "키가 있을 때만 DECR"하는 Lua가 필요하다 ([23](docs/specs_plans/23-redis-stock-key-refill.md))
- DECR 뒤에 app이 죽으면 차감된 재고가 돌아오지 않는다. 그만큼 덜 발급된다 ([08](docs/specs_plans/08-redis-db-divergence.md))
- 수량이 커서 거의 모든 요청이 당첨되면 hot row 락이 처리량 상한이 된다 (약 770 req/s, [22](docs/specs_plans/22-hot-row-winners.md) 진행 중)

## 히스토리

처리량은 로컬 측정값이라 단계 간 상대 비교로만 읽는다. 측정 조건은 각 문서에 있다.

| # | 한 일 |
|---|---|
| [01](docs/specs_plans/01-tracer-bullet.md) | FastAPI에서 PostgreSQL까지 요청이 관통하는 최소 경로를 만들었다 |
| [02](docs/specs_plans/02-race-reproduction.md) | 락 없는 발급 로직에서 초과 발급, 중복 발급, 갱신 손실이 실제로 일어나는 것을 테스트로 재현했다 |
| [03](docs/specs_plans/03-load-test-environment.md) | 자원을 고정한 bench 환경을 만들었다 (컨테이너 CPU·메모리 제한, k6, 결과 폴더에 커밋 해시) |
| [04](docs/specs_plans/04-over-issue-for-update.md) | `SELECT FOR UPDATE`로 초과 발급을 막았다. 포화 처리량 약 546 req/s |
| [14](docs/specs_plans/14-coupon-not-found.md) | 없는 쿠폰에 요청하면 500 대신 404를 준다 |
| [05](docs/specs_plans/05-duplicate-issue-unique.md) | UNIQUE 제약으로 같은 사용자의 중복 발급을 막았다 |
| [06](docs/specs_plans/06-conditional-update.md) | FOR UPDATE를 조건부 UPDATE로 바꿔서 락 보유 시간을 줄였다. 병목이 app CPU라 처리량은 오르지 않았다 |
| [17](docs/specs_plans/17-app-capacity.md) | uvloop, httptools, 워커 2개로 app 상한을 올렸다. 다음 상한은 hot row 락이었다 (약 1100 req/s) |
| [07](docs/specs_plans/07-hot-row.md) | 재고를 Redis `DECR`로 옮겨 hot row 락을 벗어났다 (약 1450 req/s). 없는 쿠폰이면 Redis 키를 만들지 않는다 (19) |
| [08](docs/specs_plans/08-redis-db-divergence.md) | Redis와 DB가 어긋나도 초과 발급이 없도록 DB 조건부 UPDATE를 최종 방어선으로 되살렸다 |
| [15](docs/specs_plans/15-not-started.md) | 시작 시각 전 요청은 409 `NOT_STARTED`로 거절한다 |
| [21](docs/specs_plans/21-redis-restart-stale-connection.md) | Redis 재시작 직후 첫 요청이 500으로 실패하는 문제는 고치지 않기로 했다. 재시도하면 재고가 이중 차감될 위험이 있다 |
| [20](docs/specs_plans/20-early-sold-out-reject.md) | 매진이면 DB에 가기 전에 Redis `GET`으로 거절한다. 포화 처리량 약 1790에서 약 2380 req/s로 올랐다 |
| [23](docs/specs_plans/23-redis-stock-key-refill.md) | Redis 재고 키가 사라지면 DB에서 `SET NX`로 다시 채운다 |
| [22](docs/specs_plans/22-hot-row-winners.md) | 진행 중. 수량이 크면 당첨자가 다시 hot row를 지나가서 처리량이 약 770 req/s로 떨어진다 |

## 배운 것

- **hot 부모 row를 참조하는 FK는 경합 지점이 된다.** 자식 INSERT의 FK 검사가 부모 row에 `FOR KEY SHARE`를 건다. 동시에 몰리면 MultiXact(락 소유자 목록) 쓰기가 폭증해서 처리량이 절반이 됐다. 같은 트랜잭션에서 부모를 먼저 UPDATE하면 이 비용이 사라진다 ([07](docs/specs_plans/07-hot-row.md))
- **파생값은 빠른 거절용으로 쓰고, 불변식은 원천 한 곳에서 원자적으로 지킨다.** Redis는 SIGKILL 뒤 값이 사라지는 게 아니라 과거로 돌아갈 수 있다. 틀렸다는 신호가 없어서 키가 사라지는 것보다 위험하다 ([08](docs/specs_plans/08-redis-db-divergence.md))
- **보상은 "실패하면 되돌린다"가 아니라 "자원을 안 썼으면 되돌린다"다.** Redis가 틀려서 난 거절까지 보상하면 틀린 값이 고정된다 ([08](docs/specs_plans/08-redis-db-divergence.md))
- **선착순의 처리량은 거절을 얼마나 싸게 하느냐로 정해진다.** 요청의 98%가 거절인데 CPU의 38%를 결과에 영향 없는 DB 작업에 쓰고 있었다 ([20](docs/specs_plans/20-early-sold-out-reject.md))
- **병목이 아닌 곳을 줄이면 처리량은 오르지 않는다.** 락 보유 시간을 줄였지만 app CPU가 먼저 포화돼서 그대로였다. 개선 전에 지금 상한을 정하는 자원부터 확인한다 ([06](docs/specs_plans/06-conditional-update.md))
