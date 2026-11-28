/**
 * Validação da distribuição de latência do stub (RQ2), chamando o stub DIRETAMENTE.
 * Mostra a média e os percentis observados, para confirmar que cada distribuição
 * tem a forma pretendida antes da série.
 *
 * Uso (Windows):
 *   k6 run --env STUB_URL=http://IP_DO_MAC:8080 --env LATENCY=tail validate_stub.js
 */
import http from 'k6/http';

const STUB_URL = (__ENV.STUB_URL || 'http://localhost:8080').replace(/\/+$/, '');
const LATENCY = (__ENV.LATENCY || 'fixed').trim().toLowerCase();

export const options = {
    vus: 50,
    duration: '40s',
    summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(99)', 'max'],
};

export default function () {
    http.get(`${STUB_URL}/stub?dist=${LATENCY}`, { timeout: '15s' });
}

export function handleSummary(data) {
    const d = data.metrics.http_req_duration.values;
    const r = (v) => Math.round(v);
    const line = `[${LATENCY}] n=${data.metrics.http_reqs.values.count} ` +
        `média=${r(d.avg)}ms mediana=${r(d.med)}ms p90=${r(d['p(90)'])}ms ` +
        `p99=${r(d['p(99)'])}ms máx=${r(d.max)}ms falhas=${(data.metrics.http_req_failed.values.rate * 100).toFixed(2)}%\n`;
    return { stdout: line };
}
