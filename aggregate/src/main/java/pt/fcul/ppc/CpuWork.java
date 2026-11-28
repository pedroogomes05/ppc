package pt.fcul.ppc;

/**
 * Trabalho de CPU por pedido (RQ2 — fator "trabalho de CPU").
 *
 * Conta os números primos de 2 até {@code limit} por divisão por tentativa,
 * à semelhança da carga CPU-bound de Pandita (2024). A quantidade de trabalho é
 * FIXA (depende só de {@code limit}), não um tempo: sob contenção de CPU mede-se
 * o efeito de ter mais trabalho do que núcleos, e não um tempo de espera.
 *
 * O resultado é devolvido e incluído na resposta HTTP, para o JIT não poder
 * eliminar o cálculo (dead code elimination).
 */
public final class CpuWork {

    private CpuWork() {
    }

    /** Número de primos em [2, limit]. Com limit <= 1 não faz trabalho e devolve 0. */
    public static long countPrimes(int limit) {
        long count = 0;
        for (int n = 2; n <= limit; n++) {
            boolean prime = true;
            for (int d = 2; (long) d * d <= n; d++) {
                if (n % d == 0) {
                    prime = false;
                    break;
                }
            }
            if (prime) {
                count++;
            }
        }
        return count;
    }
}
