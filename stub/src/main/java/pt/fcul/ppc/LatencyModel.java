package pt.fcul.ppc;

import java.util.Locale;
import java.util.concurrent.ThreadLocalRandom;

/**
 * Distribuições do atraso do stub (RQ2 — fator "latência do serviço externo").
 *
 * As três distribuições têm a MESMA média (meanMs, por omissão 1000 ms); muda só
 * a forma. Assim o volume de espera é igual e isola-se o efeito da irregularidade.
 *
 *   FIXED   — sempre meanMs (cenário da RQ1).
 *   UNIFORM — uniforme em [meanMs - spread, meanMs + spread] (por omissão 500..1500 ms).
 *   TAIL    — log-normal com média meanMs e desvio sigma do logaritmo (por omissão 0,8):
 *             mu = ln(meanMs) - sigma^2/2, atraso = exp(mu + sigma * Z), Z ~ N(0,1).
 *             Com sigma = 0,8: mediana ~730 ms, p99 ~4,7 s.
 *             Cortado em maxMs (por omissão 8000 ms) para ficar abaixo do timeout de
 *             10 s do agregador para o stub (~0,1% dos pedidos são cortados).
 */
public enum LatencyModel {
    FIXED, UNIFORM, TAIL;

    public static LatencyModel parse(String value) {
        if (value == null || value.isBlank()) {
            return FIXED;
        }
        return LatencyModel.valueOf(value.trim().toUpperCase(Locale.ROOT));
    }

    public long sampleMs(long meanMs, long uniformSpreadMs, double tailSigma, long tailMaxMs) {
        ThreadLocalRandom random = ThreadLocalRandom.current();
        return switch (this) {
            case FIXED -> meanMs;
            case UNIFORM -> random.nextLong(meanMs - uniformSpreadMs, meanMs + uniformSpreadMs + 1);
            case TAIL -> {
                double mu = Math.log(meanMs) - (tailSigma * tailSigma) / 2.0;
                long delay = Math.round(Math.exp(mu + tailSigma * random.nextGaussian()));
                yield Math.min(delay, tailMaxMs);
            }
        };
    }
}
