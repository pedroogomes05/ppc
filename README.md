# Platform Threads, Virtual Threads ou I/O Assíncrono?

Estudo empírico que compara três modelos de concorrência num microserviço Java (Spring Boot): **platform threads** (pool do Tomcat de 200 threads), **virtual threads** (Java 21) e **I/O assíncrono** (`HttpClient.sendAsync()` + `CompletableFuture`). Projeto individual de Programação Paralela e Concorrente (FCUL, 2026/27).

- **RQ1:** como variam o throughput e a latência dos três modelos com o número de pedidos concorrentes?
- **RQ2:** como influenciam (a) a distribuição da latência do serviço externo, (b) o trabalho de CPU por pedido e (c) o número de chamadas externas por pedido o desempenho relativo dos três modelos?

O artigo está em [`report/report.pdf`](report/report.pdf).

## Estrutura do repositório

| Pasta | Conteúdo |
|---|---|
| `aggregate/` | Microserviço em estudo (porta 8081): endpoints `/aggregate/{platform,virtual,async}`, com os parâmetros `dist`, `cpu` e `calls`, e `/aggregate/calibrate` para calibrar o trabalho de CPU. |
| `stub/` | Serviço externo simulado (porta 8080): atraso fixo, uniforme ou log-normal, todos com média de 1 s. |
| `benchmarks/` | Script do k6 (`benchmark.js`), scripts das séries (`run_*.ps1`), monitorização do servidor (`monitor_mac.sh`), validação do stub (`validate_stub.js`) e análise (`analyze.py`). |
| `benchmarks/results/` | Dados em bruto de cada série (`rq1`, `rq2_latency`, `rq2_cpu`, `rq2_calls`: um JSON por execução, ordem e tempos das execuções, monitorização), registo do ambiente (`setup/`) e figuras e tabelas geradas (`paper/`). |
| `report/` | Artigo: `report.tex`, `references.bib` e `report.pdf`. |
| `start_services.sh` | Compila e arranca os dois serviços com as flags da JVM fixas. |

## Requisitos

- **Servidor** (agregador e stub; no estudo, um MacBook Pro M5 com macOS): Java 21 ou superior e Maven (o script também encontra o Maven incluído no IntelliJ).
- **Gerador de carga** (no estudo, um PC com Windows 10, noutra máquina da mesma rede): [k6](https://k6.io) 2.x e PowerShell.
  Os scripts `.ps1` procuram o k6 em `C:\Windows\k6-v2.3.0-windows-amd64\` e, se não estiver aí, no `PATH`. O passo 3 precisa de o k6 estar no `PATH`, ou de se usar o caminho completo.
- **Análise:** Python 3 com `pandas`, `numpy`, `scipy` e `matplotlib`:
  ```bash
  pip install -r benchmarks/requirements.txt
  ```
- **Artigo:** LaTeX com a classe `acmart` e `latexmk`.

O hardware e as versões exatas usadas estão na Tabela 1 do artigo e em `benchmarks/results/setup/`.

## Reproduzir uma série

Cada série corresponde a uma RQ ou a um fator da RQ2:

| Série | Script (no gerador) | Condições |
|---|---|---|
| `rq1` | `run_all.ps1` | 10, 100, 500, 1000 e 2000 clientes |
| `rq2_latency` | `run_rq2_latency.ps1` | 1000 clientes; atraso fixo, uniforme e cauda longa |
| `rq2_cpu` | `run_rq2_cpu.ps1` | 1000 clientes; trabalho de CPU nenhum, moderado e elevado |
| `rq2_calls` | `run_rq2_calls.ps1` | 1000 clientes; 1, 3 e 5 chamadas por pedido |

1. **Servidor, terminal 1:** arrancar os serviços (fica a correr; Ctrl+C pára os dois):
   ```bash
   ./start_services.sh
   ```
   Compila os dois serviços, arranca-os com `-Xms1g -Xmx1g -XX:+UseG1GC`, grava os logs em `logs/` e o ambiente em `benchmarks/results/setup/`.
2. **Servidor, terminal 2:** iniciar a monitorização (CPU e threads com `ps`, heap e GC com `jstat`, a cada segundo); parar com Ctrl+C no fim da série:
   ```bash
   cd benchmarks
   ./monitor_mac.sh rq1        # ou rq2_latency, rq2_cpu, rq2_calls
   ```
3. **Gerador (opcional, só na RQ2a):** confirmar a distribuição do atraso do stub:
   ```powershell
   cd benchmarks
   k6 run --env STUB_URL=http://<IP_DO_SERVIDOR>:8080 --env LATENCY=tail validate_stub.js
   ```
4. **Gerador:** correr a série:
   ```powershell
   cd benchmarks
   .\run_all.ps1 -BaseUrl http://<IP_DO_SERVIDOR>:8081
   ```
   Cada script faz uma execução de aquecimento por modelo (descartada) e depois 10 repetições de cada condição, em ordem aleatória. Cada execução tem 10 s de aquecimento em rampa e 30 s de medição. Os resultados ficam em `benchmarks/results/<série>/`: um JSON por execução, mais `run_order_*.csv` e `run_timings_*.csv`.
5. **Juntar os dados:** colocar os ficheiros do gerador e os da monitorização na mesma pasta `benchmarks/results/<série>/` (no estudo, através deste repositório).

Antes de cada série os serviços devem ser reiniciados (passo 1).

## Gerar as figuras e tabelas

```bash
cd benchmarks
python3 analyze.py
```

Lê os dados em bruto das quatro séries e escreve em `benchmarks/results/paper/`:
- `figures/`: as figuras do artigo (PDF e PNG). A Figura 7 do artigo (`fig8_calls_threads_cropped.png`) é um recorte manual da `fig7_rq2_calls_resources`, só com o painel das threads;
- `tables/`: as tabelas em LaTeX (`tab*.tex`) e as estatísticas em CSV (medianas e IQR, testes de Mann-Whitney U, rácios com IC 95% por bootstrap, d de Cohen e recursos);
- `summary.txt`: os números principais e o veredito das hipóteses.

## Compilar o artigo

```bash
cd report
latexmk -pdf report.tex
```

O artigo lê as figuras e tabelas diretamente de `benchmarks/results/paper/`.

## Nota sobre o ambiente

Os valores absolutos dependem do hardware e da rede (no estudo, o servidor estava ligado por Wi-Fi). Para comparar com o artigo, convém manter o pool do Tomcat em 200 threads e o atraso médio do stub em 1 s, porque é a relação entre o número de clientes e o tamanho do pool que determina quando virtual e async ganham vantagem.
