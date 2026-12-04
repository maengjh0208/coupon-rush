#!/usr/bin/env bash
set -euo pipefail

RATES=${RATES:-"100 300 500 700 1000"}
RUNS=${RUNS:-3}
QTY=${QTY:-100000}

COMPOSE="docker compose -f docker-compose.yaml -f docker-compose.bench.yaml"
OUT="bench-results/$(date +%Y%m%d-%H%M%S)-$(git rev-parse --short HEAD)"

mkdir -p "$OUT"
$COMPOSE up -d

for rate in $RATES; do
  for run in $(seq 1 "$RUNS"); do
    $COMPOSE stop worker
    $COMPOSE exec -T app python scripts/reset_db.py "$QTY"
    $COMPOSE start worker

    file="$OUT/rate${rate}-run${run}.txt"
    echo "RATE=$rate run=$run"
    k6 run --quiet -e RATE="$rate" k6/issue.js > "$file" 2>&1

    SECONDS=0  # bash 내장 변수: 대입한 뒤부터 경과한 초
    while true; do
      pending=$($COMPOSE exec -T postgres psql -U coupon_rush -tAc "SELECT count(*) FROM issue_request WHERE status = 'pending';")
      [ "$pending" -eq 0 ] && break
      [ "$SECONDS" -ge 300 ] && { echo "drain timeout pending=$pending" >> "$file"; break; }
      sleep 1
    done
    drain=$SECONDS

    rows=$($COMPOSE exec -T postgres psql -U coupon_rush -tAc "SELECT count(*) FROM coupon_issue;")
    sold_out=$($COMPOSE exec -T postgres psql -U coupon_rush -tAc "SELECT count(*) FROM issue_request WHERE status = 'sold_out';")
    stock=$($COMPOSE exec -T redis redis-cli GET coupon:1:stock)
    echo "drain_seconds=$drain issue_rows=$rows redis_stock=$stock sold_out=$sold_out sum=$((rows + stock + sold_out))" >> "$file"

    sleep 5
  done
done

echo "결과: $OUT"
$COMPOSE down