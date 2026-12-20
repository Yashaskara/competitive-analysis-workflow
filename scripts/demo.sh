#!/usr/bin/env bash
# Walk through the demo with curl. Requires: KEY_A, KEY_B (from create_customer) and jq.
#   KEY_A=cak_... KEY_B=cak_... ./scripts/demo.sh
set -euo pipefail
API=${API:-http://localhost:8000}
: "${KEY_A:?set KEY_A}" "${KEY_B:?set KEY_B}"
auth() { echo "Authorization: Bearer $1"; }

echo "== Who am I / connected senders"
curl -s "$API/me" -H "$(auth "$KEY_A")" | jq '{name, sender: .email_connection.email_address}'
curl -s "$API/me" -H "$(auth "$KEY_B")" | jq '{name, sender: .email_connection.email_address}'

echo "== Submit both analyses (same backend, same n8n workflow)"
A=$(curl -s -X POST "$API/analyses" -H "$(auth "$KEY_A")" -H 'content-type: application/json' -d @samples/customer_a_request.json | jq -r .id)
B=$(curl -s -X POST "$API/analyses" -H "$(auth "$KEY_B")" -H 'content-type: application/json' -d @samples/customer_b_request.json | jq -r .id)
echo "A=$A  B=$B"

wait_for() {
  while :; do
    s=$(curl -s "$API/analyses/$2" -H "$(auth "$1")" | jq -r .status)
    echo "  $2: $s"
    [[ $s == completed || $s == failed ]] && break
    sleep 10
  done
}
wait_for "$KEY_A" "$A"
wait_for "$KEY_B" "$B"

echo "== Isolation: A asks for B's report and tries to email it (expect 404, 404)"
curl -s -o /dev/null -w "%{http_code}\n" "$API/analyses/$B/report" -H "$(auth "$KEY_A")"
curl -s -o /dev/null -w "%{http_code}\n" -X POST "$API/analyses/$B/deliver" -H "$(auth "$KEY_A")"

echo "== Deliver each report from its own customer's Gmail"
curl -s -X POST "$API/analyses/$A/deliver" -H "$(auth "$KEY_A")" | jq '{status, from_address, to_address, provider_message_id, error}'
curl -s -X POST "$API/analyses/$B/deliver" -H "$(auth "$KEY_B")" | jq '{status, from_address, to_address, provider_message_id, error}'

echo "== Save reports"
curl -s "$API/analyses/$A/report?format=html" -H "$(auth "$KEY_A")" > report_A.html
curl -s "$API/analyses/$B/report?format=html" -H "$(auth "$KEY_B")" > report_B.html
echo "wrote report_A.html report_B.html"
