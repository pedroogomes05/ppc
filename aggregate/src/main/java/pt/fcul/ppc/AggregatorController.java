package pt.fcul.ppc;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;

/**
 * Agregador — compara três modelos de concorrência no mesmo endpoint base.
 *
 * GET /aggregate/platform  → platform thread  + chamada HTTP bloqueante (baseline)
 * GET /aggregate/virtual   → virtual thread   + chamada HTTP bloqueante
 * GET /aggregate/async     → HttpClient.sendAsync() + CompletableFuture
 *
 * Em todos os casos o trabalho realizado é idêntico: uma chamada ao /stub.
 * Só o modelo de concorrência muda — é isso que queremos medir.
 */
@RestController
@RequestMapping("/aggregate")
public class AggregatorController {

    private static final Logger log = LoggerFactory.getLogger(AggregatorController.class);

    private final HttpClient httpClient;
    private final ExecutorService virtualThreadExecutor;
    private final ExecutorService platformFanOutExecutor;

    @Value("${stub.url:http://localhost:8080/stub}")
    private String stubUrl;

    /** RQ2 (CPU): limite da contagem de primos por nível; calibrar em application.properties. */
    @Value("${cpu.moderate-limit:50000}")
    private int cpuModerateLimit;

    @Value("${cpu.high-limit:300000}")
    private int cpuHighLimit;

    /**
     * Converte o nível de CPU pedido (none | moderate | high) no limite da contagem
     * de primos. Sem parâmetro = none (cenário da RQ1).
     */
    private int cpuLimit(String cpu) {
        if (cpu == null || cpu.isBlank() || cpu.equals("none")) {
            return 0;
        }
        return switch (cpu) {
            case "moderate" -> cpuModerateLimit;
            case "high" -> cpuHighLimit;
            default -> throw new IllegalArgumentException("cpu inválido: " + cpu);
        };
    }

    /** Distribuições de latência aceites pelo stub (RQ2). */
    private static final Set<String> LATENCY_DISTS = Set.of("fixed", "uniform", "tail");

    /**
     * URI da chamada ao stub. O parâmetro "dist" (RQ2) é apenas reencaminhado ao stub,
     * da mesma forma nos três modos; sem ele, o stub usa o atraso fixo (cenário da RQ1).
     */
    private URI stubUri(String dist) {
        if (dist == null || dist.isBlank()) {
            return URI.create(stubUrl);
        }
        if (!LATENCY_DISTS.contains(dist)) {
            throw new IllegalArgumentException("dist inválido: " + dist);
        }
        return URI.create(stubUrl + "?dist=" + dist);
    }

    public AggregatorController(HttpClient httpClient,
                                @Qualifier("virtualThreadExecutor") ExecutorService virtualThreadExecutor,
                                @Qualifier("platformFanOutExecutor") ExecutorService platformFanOutExecutor) {
        this.httpClient = httpClient;
        this.virtualThreadExecutor = virtualThreadExecutor;
        this.platformFanOutExecutor = platformFanOutExecutor;
    }

    /** RQ2 (chamadas por pedido): nº de chamadas ao stub; sem parâmetro = 1 (RQ1). */
    private static int callCount(Integer calls) {
        if (calls == null) {
            return 1;
        }
        if (calls < 1 || calls > 10) {
            throw new IllegalArgumentException("calls inválido: " + calls);
        }
        return calls;
    }

    private HttpRequest stubRequest(String dist) {
        return HttpRequest.newBuilder()
                .uri(stubUri(dist))
                .timeout(Duration.ofSeconds(10))
                .GET()
                .build();
    }

    // =========================================================================
    // Variante 1 — Platform Thread (baseline)
    //
    // COMO FUNCIONA:
    //   1. O pedido HTTP chega ao Tomcat.
    //   2. O Tomcat retira uma thread do seu pool fixo (ex: exec-1, exec-2...)
    //      e entrega o pedido a essa thread.
    //   3. Essa thread executa doWork(): faz a chamada HTTP ao stub com
    //      httpClient.send() — um método BLOQUEANTE.
    //   4. Enquanto o stub está a "dormir" os 50 ms, a thread fica PARADA
    //      (bloqueada) sem fazer nada. Não pode ser usada para outros pedidos.
    //   5. Quando o stub responde, a thread constrói a resposta e devolve.
    //
    // IMPLICAÇÃO:
    //   Com um pool de 200 threads (limite padrão do Tomcat) e 500 pedidos
    //   concorrentes, os últimos 300 pedidos ficam numa fila de espera até
    //   que uma thread fique livre — o que faz a latência disparar (p99 alto).
    // =========================================================================
    @GetMapping("/platform")
    public Map<String, Object> handlePlatform(
            @RequestParam(name = "dist", required = false) String dist,
            @RequestParam(name = "cpu", required = false) String cpu,
            @RequestParam(name = "calls", required = false) Integer calls) throws IOException, InterruptedException {
        int n = callCount(calls);
        if (n > 1) {
            // RQ2: a thread do Tomcat entrega as n chamadas ao pool de platform threads
            // e fica BLOQUEADA à espera de todas.
            return doFanOut("platform", dist, cpuLimit(cpu), n, platformFanOutExecutor);
        }
        return doWork("platform", dist, cpuLimit(cpu));
    }


    // =========================================================================
    // Variante 2 — Virtual Thread
    //
    // COMO FUNCIONA:
    //   1. O pedido HTTP chega ao Tomcat (numa platform thread do pool).
    //   2. Criamos um Executor especial que cria uma nova Virtual Thread
    //      por cada tarefa submetida.
    //   3. O trabalho (doWork) é submetido a essa Virtual Thread e devolvido
    //      ao Spring MVC como CompletableFuture. A thread do Tomcat é libertada.
    //   4. Quando a virtual thread bloqueia no I/O (httpClient.send()),
    //      a JVM DESMONTA essa virtual thread do seu carrier thread (uma
    //      thread real do OS) e usa esse carrier thread para executar
    //      outras virtual threads que estejam prontas.
    //   5. Quando o stub responde, a JVM remonta a virtual thread no carrier
    //      thread e ela termina o trabalho.
    //
    // IMPLICAÇÃO:
    //   Com 10.000 pedidos concorrentes podemos ter 10.000 virtual threads,
    //   mas o número de carrier threads (threads reais do OS) continua
    //   pequeno — igual ao nº de CPUs. Não há fila de espera por threads,
    //   apenas por carrier threads disponíveis (que são libertados no I/O).
    // =========================================================================
    @GetMapping("/virtual")
    public CompletableFuture<Map<String, Object>> handleVirtual(
            @RequestParam(name = "dist", required = false) String dist,
            @RequestParam(name = "cpu", required = false) String cpu,
            @RequestParam(name = "calls", required = false) Integer calls) {
        int cpuLimit = cpuLimit(cpu);
        int n = callCount(calls);
        String requestThread = Thread.currentThread().toString();
        log.info("[virtual] Pedido recebido | requestThread={}", requestThread);

        return CompletableFuture.supplyAsync(() -> {
            try {
                // RQ2: com n > 1, cada chamada corre na sua própria virtual thread.
                Map<String, Object> result = new HashMap<>(n > 1
                        ? doFanOut("virtual", dist, cpuLimit, n, virtualThreadExecutor)
                        : doWork("virtual", dist, cpuLimit));
                result.put("threadRequest", requestThread);
                return result;
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new CompletionException(e);
            } catch (IOException e) {
                throw new CompletionException(e);
            }
        }, virtualThreadExecutor);
    }


    // =========================================================================
    // Variante 3 — Async (I/O Não-Bloqueante com CompletableFuture)
    //
    // COMO FUNCIONA:
    //   1. O pedido HTTP chega ao Tomcat (numa platform thread do pool).
    //   2. Criamos o pedido HTTP ao stub e chamamos sendAsync() —
    //      um método NÃO-BLOQUEANTE que devolve imediatamente um
    //      CompletableFuture (uma "promessa de resposta futura").
    //   3. A thread do Tomcat NÃO fica à espera! Em vez disso, retornamos
    //      o CompletableFuture ao Spring MVC. O Spring regista um callback
    //      e LIBERTA a thread do Tomcat imediatamente para servir outros pedidos.
    //   4. Quando o stub finalmente responde, o HttpClient usa o seu
    //      próprio thread pool interno para activar o callback (thenApply).
    //   5. É esse callback que constrói a resposta final.
    //
    // NOTA SOBRE AS THREADS NA RESPOSTA:
    //   "threadRequest"    — thread do Tomcat que recebeu o pedido (libertada imediatamente)
    //   "threadCompletion" — thread do HttpClient que processou a resposta do stub
    //   São SEMPRE threads diferentes — essa é a prova visual de que o modelo é assíncrono!
    //
    // IMPLICAÇÃO:
    //   O Tomcat consegue aceitar muito mais pedidos concorrentes porque as
    //   suas threads não ficam bloqueadas à espera de I/O. A thread só é usada
    //   no início (para lançar o pedido) e no fim (para enviar a resposta).
    // =========================================================================
    @GetMapping("/async")
    public CompletableFuture<Map<String, Object>> handleAsync(
            @RequestParam(name = "dist", required = false) String dist,
            @RequestParam(name = "cpu", required = false) String cpu,
            @RequestParam(name = "calls", required = false) Integer calls) {
        int cpuLimit = cpuLimit(cpu);
        int n = callCount(calls);
        if (n > 1) {
            return asyncFanOut(dist, cpuLimit, n);
        }
        // Capturamos a thread AGORA — antes de qualquer coisa assíncrona
        String requestThread = Thread.currentThread().toString();
        log.info("[async] Pedido recebido | thread={}", requestThread);

        HttpRequest request = HttpRequest.newBuilder()
                .uri(stubUri(dist))
                .timeout(Duration.ofSeconds(10))
                .GET()
                .build();

        long start = System.nanoTime();

        // sendAsync() dispara o pedido HTTP e devolve IMEDIATAMENTE.
        // A thread do Tomcat fica livre — o Spring MVC aguarda o CompletableFuture.
        return httpClient
                .sendAsync(request, HttpResponse.BodyHandlers.ofString())
                .thenApply(response -> {
                    // Este código corre numa thread DIFERENTE (do pool interno do HttpClient),
                    // quando o stub finalmente responde.
                    long elapsedMs = (System.nanoTime() - start) / 1_000_000;
                    String completionThread = Thread.currentThread().toString();

                    // RQ2 (CPU): o trabalho corre aqui, no thenApply, ou seja, na thread
                    // do HttpClient que completou a resposta (forma natural deste modelo).
                    long primes = CpuWork.countPrimes(cpuLimit);

                    log.info("[async] Resposta recebida | elapsedMs={} | completionThread={}",
                            elapsedMs, completionThread);

                    return Map.of(
                            "mode",             "async",
                            "threadRequest",    requestThread,    // thread do Tomcat (já foi libertada)
                            "threadCompletion", completionThread, // thread do HttpClient (processou a resposta)
                            "elapsedMs",        elapsedMs,
                            "stubStatus",       response.statusCode(),
                            "stubResponse",     response.body(),
                            "primes",           primes
                    );
                });
    }


    // =========================================================================
    // Lógica comum às variantes bloqueantes (platform e virtual):
    //   1. Registar thread que está a tratar o pedido
    //   2. Fazer chamada bloqueante ao stub com httpClient.send()
    //   3. Medir tempo decorrido (System.nanoTime() para precisão)
    //   4. Devolver resultado com metadados da thread
    // =========================================================================
    private Map<String, Object> doWork(String mode, String dist, int cpuLimit) throws IOException, InterruptedException {
        String threadName = Thread.currentThread().toString();
        log.info("[{}] Pedido recebido | thread={}", mode, threadName);

        HttpRequest request = HttpRequest.newBuilder()
                .uri(stubUri(dist))
                .timeout(Duration.ofSeconds(10))
                .GET()
                .build();

        long start = System.nanoTime();

        // BLOQUEANTE: a thread fica parada aqui até o stub responder
        HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());

        long elapsedMs = (System.nanoTime() - start) / 1_000_000;

        // RQ2 (CPU): trabalho de CPU depois da resposta, na mesma thread do pedido
        // (thread do Tomcat no modo platform; virtual thread no modo virtual).
        long primes = CpuWork.countPrimes(cpuLimit);

        log.info("[{}] Resposta recebida | elapsedMs={} | thread={}", mode, elapsedMs, threadName);

        return Map.of(
                "mode",         mode,
                "thread",       threadName,
                "elapsedMs",    elapsedMs,
                "stubStatus",   response.statusCode(),
                "stubResponse", response.body(),
                "primes",       primes
        );
    }

    // =========================================================================
    // RQ2 — várias chamadas ao stub por pedido, EM PARALELO (fan-out).
    // Cada modelo usa a sua forma natural:
    //   platform: n tarefas num pool de platform threads (cached) + Future.get()
    //   virtual : n tarefas, cada uma na sua virtual thread       + Future.get()
    //   async   : n sendAsync() + CompletableFuture.allOf()  (nenhuma thread espera)
    // O trabalho de CPU (se houver) é feito uma vez, depois de chegarem todas.
    // =========================================================================
    private Map<String, Object> doFanOut(String mode, String dist, int cpuLimit, int calls,
                                         ExecutorService executor) throws IOException, InterruptedException {
        HttpRequest request = stubRequest(dist);
        long start = System.nanoTime();

        List<Future<HttpResponse<String>>> futures = new ArrayList<>(calls);
        for (int i = 0; i < calls; i++) {
            futures.add(executor.submit(() -> httpClient.send(request, HttpResponse.BodyHandlers.ofString())));
        }

        List<Integer> statuses = new ArrayList<>(calls);
        List<String> bodies = new ArrayList<>(calls);
        try {
            for (Future<HttpResponse<String>> future : futures) {
                HttpResponse<String> response = future.get();   // BLOQUEANTE
                statuses.add(response.statusCode());
                bodies.add(response.body());
            }
        } catch (ExecutionException e) {
            throw new IOException("Falha numa chamada ao stub", e.getCause());
        }

        long elapsedMs = (System.nanoTime() - start) / 1_000_000;
        long primes = CpuWork.countPrimes(cpuLimit);

        return Map.of(
                "mode",          mode,
                "calls",         calls,
                "thread",        Thread.currentThread().toString(),
                "elapsedMs",     elapsedMs,
                "stubStatuses",  statuses,
                "stubResponses", bodies,
                "primes",        primes
        );
    }

    private CompletableFuture<Map<String, Object>> asyncFanOut(String dist, int cpuLimit, int calls) {
        HttpRequest request = stubRequest(dist);
        long start = System.nanoTime();

        List<CompletableFuture<HttpResponse<String>>> futures = new ArrayList<>(calls);
        for (int i = 0; i < calls; i++) {
            futures.add(httpClient.sendAsync(request, HttpResponse.BodyHandlers.ofString()));
        }

        return CompletableFuture.allOf(futures.toArray(new CompletableFuture[0]))
                .thenApply(ignored -> {
                    List<Integer> statuses = new ArrayList<>(calls);
                    List<String> bodies = new ArrayList<>(calls);
                    for (CompletableFuture<HttpResponse<String>> future : futures) {
                        HttpResponse<String> response = future.join();   // já concluído
                        statuses.add(response.statusCode());
                        bodies.add(response.body());
                    }
                    long elapsedMs = (System.nanoTime() - start) / 1_000_000;
                    long primes = CpuWork.countPrimes(cpuLimit);   // na thread que completou

                    return Map.<String, Object>of(
                            "mode",             "async",
                            "calls",            calls,
                            "threadCompletion", Thread.currentThread().toString(),
                            "elapsedMs",        elapsedMs,
                            "stubStatuses",     statuses,
                            "stubResponses",    bodies,
                            "primes",           primes
                    );
                });
    }

    // =========================================================================
    // Calibração do trabalho de CPU (RQ2) — NÃO usar durante as medições.
    //
    // GET /aggregate/calibrate            -> tabela para vários limites
    // GET /aggregate/calibrate?limit=N    -> só o limite N
    //
    // Mede, numa única thread e sem concorrência, quanto custa countPrimes(limit)
    // neste processador: aquecimento (JIT) e depois 30 medições com nanoTime(),
    // devolvendo a mediana em ms (como nas aulas: warm-up + mediana).
    // =========================================================================
    @GetMapping("/calibrate")
    public Map<String, Object> calibrate(@RequestParam(name = "limit", required = false) Integer limit) {
        List<Integer> limits = (limit != null)
                ? List.of(limit)
                : List.of(10_000, 20_000, 50_000, 100_000, 200_000, 300_000, 500_000);

        long sink = 0;
        for (int i = 0; i < 300; i++) {          // aquecimento do JIT
            sink += CpuWork.countPrimes(20_000);
        }

        Map<String, Object> medianMsByLimit = new LinkedHashMap<>();
        for (int lim : limits) {
            double[] times = new double[30];
            for (int i = 0; i < times.length; i++) {
                long start = System.nanoTime();
                sink += CpuWork.countPrimes(lim);
                times[i] = (System.nanoTime() - start) / 1_000_000.0;
            }
            Arrays.sort(times);
            medianMsByLimit.put(String.valueOf(lim), Math.round(times[times.length / 2] * 100) / 100.0);
        }

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("availableProcessors", Runtime.getRuntime().availableProcessors());
        result.put("configuredModerateLimit", cpuModerateLimit);
        result.put("configuredHighLimit", cpuHighLimit);
        result.put("medianMsByLimit", medianMsByLimit);
        result.put("sink", sink);                // consome o resultado (evita DCE)
        return result;
    }
}
