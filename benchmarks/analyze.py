"""Análise completa do estudo (RQ1 + RQ2) -> figuras e tabelas do paper.

Uso:   python analyze.py
Lê:    results/rq1, results/rq2_latency, results/rq2_cpu, results/rq2_calls
       (um JSON por execução + run_timings + mac_monitor + jstat), results/setup
Gera:  results/paper/figures/fig1..fig7 (.pdf e .png)
       results/paper/tables/*.csv  e  *.tex (LaTeX, booktabs)
       results/paper/summary.txt   (números-chave para o texto)

Método (pp1.md, secções 7 e 8):
  - descritiva: mediana e IQR (Q1-Q3) das 10 repetições de cada condição;
  - teste: Mann-Whitney U bilateral (não assume normalidade);
  - tamanho do efeito: rácio das medianas ("speedup") com IC 95% por bootstrap
    (percentil, 10 000 reamostragens, semente fixa) e Cohen's d.
Requer: pandas, numpy, matplotlib, scipy
"""

import glob
import json
import math
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu

BASE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(BASE, 'results')
OUT = os.path.join(RES, 'paper')
FIG = os.path.join(OUT, 'figures')
TAB = os.path.join(OUT, 'tables')
for d in (FIG, TAB):
    os.makedirs(d, exist_ok=True)

SEED = 42
N_BOOT = 10_000
TOMCAT_THREADS = 200
PRACTICAL = 0.05  # diferença < 5% considerada sem relevância prática (pp1, 8.3)
MODES = ['platform', 'virtual', 'async']
LABEL = {'platform': 'Platform', 'virtual': 'Virtual', 'async': 'Async'}
STYLE = {  # paleta categórica validada (contraste baixo compensado por marcadores + legenda)
    'platform': dict(color='#f47230', marker='o', ls='-'),
    'virtual': dict(color='#257de0', marker='s', ls='--'),
    'async': dict(color='#00b894', marker='^', ls=':'),
}
PAIRS = [('virtual', 'platform'), ('async', 'platform'), ('virtual', 'async')]
LAT = ['p50_ms', 'p95_ms', 'p99_ms']

# Fator de cada série: (pasta, coluna do JSON, ordem dos níveis, rótulo)
SERIES = {
    'rq1': ('rq1', 'vus', [10, 100, 500, 1000, 2000], 'VUs'),
    'latency': ('rq2_latency', 'latency_dist', ['fixed', 'uniform', 'tail'], 'Latência do stub'),
    'cpu': ('rq2_cpu', 'cpu_level', ['none', 'moderate', 'high'], 'Trabalho de CPU'),
    'calls': ('rq2_calls', 'calls_per_request', [1, 3, 5], 'Chamadas por pedido'),
}
LEVEL_LABEL = {'fixed': 'fixa', 'uniform': 'uniforme', 'tail': 'cauda longa',
               'none': 'nenhum', 'moderate': 'moderado', 'high': 'alto'}

plt.rcParams.update({'font.size': 9, 'axes.titlesize': 9, 'legend.fontsize': 8,
                     'figure.dpi': 150, 'savefig.bbox': 'tight'})


# ============================================================== carregamento
def load_runs(folder):
    rows = []
    for f in sorted(glob.glob(os.path.join(RES, folder, '*_vus*.json'))):
        with open(f, encoding='utf-8') as fh:
            rows.append(json.load(fh))
    if not rows:
        raise FileNotFoundError(f'Sem resultados em results/{folder}')
    df = pd.DataFrame(rows)
    df['run_id'] = df['run_id'].astype(str)
    return df


def _parse_jstat_line(fields):
    """jstat -gc com vírgula decimal (locale pt): 12 valores com 1 casa decimal,
    depois YGC, YGCT(3), FGC, FGCT(3), CGC, CGCT(3), GCT(3). Aceita também ponto."""
    names = ['S0C', 'S1C', 'S0U', 'S1U', 'EC', 'EU', 'OC', 'OU', 'MC', 'MU', 'CCSC', 'CCSU',
             'YGC', 'YGCT', 'FGC', 'FGCT', 'CGC', 'CGCT', 'GCT']
    if len(fields) == len(names):  # já com ponto decimal
        return dict(zip(names, map(float, fields)))
    it = iter(fields)
    vals = {}
    for n in names[:12]:
        vals[n] = float(f'{next(it)}.{next(it)}')
    for n in names[12:]:
        vals[n] = float(next(it)) if n in ('YGC', 'FGC', 'CGC') else float(f'{next(it)}.{next(it)}')
    return vals


def load_jstat(folder, service):
    files = glob.glob(os.path.join(RES, folder, f'jstat_{service}_*.csv'))
    rows = []
    for f in files:
        with open(f) as fh:
            next(fh)
            for line in fh:
                parts = line.rstrip('\n').split(',')
                try:
                    v = _parse_jstat_line(parts[1:])
                except (StopIteration, ValueError):
                    continue
                v['ts'] = parts[0]
                rows.append(v)
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df['ts'] = pd.to_datetime(df['ts'], utc=True)
    df['heap_used_mb'] = (df.S0U + df.S1U + df.EU + df.OU) / 1024
    return df


def load_monitor(folder):
    files = glob.glob(os.path.join(RES, folder, 'mac_monitor_*.csv'))
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    df['ts'] = pd.to_datetime(df['timestamp_utc'], utc=True)
    return df


def load_timings(folder):
    f = glob.glob(os.path.join(RES, folder, 'run_timings_*.csv'))[0]
    t = pd.read_csv(f, encoding='utf-8-sig')
    t['run_id'] = t['run_id'].astype(str)
    # Janela de medição: começa 10 s depois (warm-up) e dura 30 s. Margens de 2 s
    # para desvios entre os relógios do Windows (k6) e do Mac (monitor).
    start = pd.to_datetime(t['started_at_utc'], utc=True)
    t['win_start'] = start + pd.Timedelta(seconds=12)
    t['win_end'] = start + pd.Timedelta(seconds=38)
    return t[['run_id', 'win_start', 'win_end']]


def resources_per_run(folder):
    """Por execução: threads do SO, CPU e RSS (monitor) e heap/GC (jstat), na janela de medição."""
    t = load_timings(folder)
    mon = load_monitor(folder)
    js = {s: load_jstat(folder, s) for s in ('aggregate', 'stub')}
    out = []
    for _, r in t.iterrows():
        row = {'run_id': r.run_id}
        for svc in ('aggregate', 'stub'):
            w = mon[(mon.service == svc) & (mon.ts >= r.win_start) & (mon.ts <= r.win_end)]
            row[f'{svc}_threads'] = w.threads.median() if len(w) else np.nan
            row[f'{svc}_cpu'] = w.cpu_percent.median() if len(w) else np.nan
            row[f'{svc}_rss_mb'] = w.rss_kb.median() / 1024 if len(w) else np.nan
            j = js[svc]
            wj = j[(j.ts >= r.win_start) & (j.ts <= r.win_end)] if len(j) else j
            if len(wj) >= 2:
                row[f'{svc}_heap_mb'] = wj.heap_used_mb.median()
                row[f'{svc}_gc_count'] = (wj.YGC.iloc[-1] - wj.YGC.iloc[0]) + (wj.FGC.iloc[-1] - wj.FGC.iloc[0])
                row[f'{svc}_gc_time_ms'] = (wj.GCT.iloc[-1] - wj.GCT.iloc[0]) * 1000
            else:
                row[f'{svc}_heap_mb'] = row[f'{svc}_gc_count'] = row[f'{svc}_gc_time_ms'] = np.nan
        out.append(row)
    return pd.DataFrame(out)


# ================================================================= estatística
def q1(x): return np.percentile(x, 25)
def q3(x): return np.percentile(x, 75)


def bootstrap_ratio_ci(a, b, rng):
    ra = rng.choice(a, size=(N_BOOT, a.size), replace=True)
    rb = rng.choice(b, size=(N_BOOT, b.size), replace=True)
    return np.percentile(np.median(ra, axis=1) / np.median(rb, axis=1), [2.5, 97.5])


def cohens_d(a, b):
    na, nb = a.size, b.size
    sp = math.sqrt(((na - 1) * a.var(ddof=1) + (nb - 1) * b.var(ddof=1)) / (na + nb - 2))
    return (a.mean() - b.mean()) / sp if sp > 0 else np.nan


def describe(df, key, levels):
    rows = []
    for lvl in levels:
        for m in MODES:
            g = df[(df[key] == lvl) & (df['mode'] == m)]
            row = {'level': lvl, 'mode': m, 'runs': len(g),
                   'errors_total': int(g.get('error_rate', pd.Series([0])).gt(0).sum())}
            for col in ['throughput'] + LAT:
                x = g[col].to_numpy()
                row[f'{col}_median'], row[f'{col}_q1'], row[f'{col}_q3'] = np.median(x), q1(x), q3(x)
            rows.append(row)
    return pd.DataFrame(rows)


def compare(df, key, levels, rng):
    rows = []
    for lvl in levels:
        d = df[df[key] == lvl]
        for a_mode, b_mode in PAIRS:
            for metric in ['throughput'] + LAT:
                a = d.loc[d['mode'] == a_mode, metric].to_numpy(float)
                b = d.loc[d['mode'] == b_mode, metric].to_numpy(float)
                _, p = mannwhitneyu(a, b, alternative='two-sided')
                lo, hi = bootstrap_ratio_ci(a, b, rng)
                rows.append({'level': lvl, 'A': a_mode, 'B': b_mode, 'metric': metric,
                             'median_A': np.median(a), 'median_B': np.median(b),
                             'ratio': np.median(a) / np.median(b), 'ci_low': lo, 'ci_high': hi,
                             'p_value': p, 'cohens_d': cohens_d(a, b)})
    return pd.DataFrame(rows)


def get(cmp, lvl, a, b, metric):
    r = cmp[(cmp.level == lvl) & (cmp.A == a) & (cmp.B == b) & (cmp.metric == metric)]
    return r.iloc[0]


# =================================================================== figuras
def style_ax(ax, grid='y'):
    ax.spines[['top', 'right']].set_visible(False)
    ax.grid(axis=grid, color='#e6e6e6', lw=0.7)
    ax.set_axisbelow(True)


def save(fig, name):
    for ext in ('pdf', 'png'):
        fig.savefig(os.path.join(FIG, f'{name}.{ext}'), dpi=200)
    plt.close(fig)


def line_with_iqr(ax, desc, metric, levels, scale=1.0):
    for m in MODES:
        d = desc[desc['mode'] == m].set_index('level').loc[levels]
        med = d[f'{metric}_median'] / scale
        err = [med - d[f'{metric}_q1'] / scale, d[f'{metric}_q3'] / scale - med]
        s = STYLE[m]
        ax.errorbar(levels, med, yerr=err, color=s['color'], marker=s['marker'], ls=s['ls'],
                    lw=1.6, ms=5, capsize=3, label=LABEL[m])


def log_x(ax, levels):
    ax.set_xscale('log')
    ax.set_xticks(levels, [f'{v // 1000}k' if v >= 1000 else str(v) for v in levels])
    ax.xaxis.set_minor_locator(ticker.NullLocator())


def plain_log_y(ax):
    fmt_ = ticker.FuncFormatter(lambda v, _: f'{v:g}')
    ax.yaxis.set_major_formatter(fmt_)
    ax.yaxis.set_minor_formatter(fmt_)
    ax.tick_params(axis='y', which='minor', labelsize=7)


def grouped_boxplots(ax, df, key, levels, metric, scale=1.0):
    """Um grupo por nível, uma caixa por modo, com os pontos de cada repetição."""
    rng = np.random.default_rng(SEED)
    width = 0.24
    for i, lvl in enumerate(levels):
        for j, m in enumerate(MODES):
            x = df[(df[key] == lvl) & (df['mode'] == m)][metric].to_numpy() / scale
            pos = i + (j - 1) * (width + 0.04)
            bp = ax.boxplot(x, positions=[pos], widths=width, patch_artist=True, showfliers=False,
                            medianprops=dict(color='#1a1a1a', lw=1.2))
            bp['boxes'][0].set(facecolor=STYLE[m]['color'], alpha=0.35, edgecolor=STYLE[m]['color'])
            for k in ('whiskers', 'caps'):
                for el in bp[k]:
                    el.set(color=STYLE[m]['color'])
            ax.scatter(pos + rng.uniform(-0.05, 0.05, x.size), x, s=7, color=STYLE[m]['color'],
                       marker=STYLE[m]['marker'], zorder=3, lw=0)
    ax.set_xticks(range(len(levels)), [LEVEL_LABEL.get(l, str(l)) for l in levels])
    ax.set_xlim(-0.5, len(levels) - 0.5)


def mode_legend(fig_or_ax, **kw):
    handles = [plt.Line2D([], [], color=STYLE[m]['color'], marker=STYLE[m]['marker'],
                          ls=STYLE[m]['ls'], label=LABEL[m]) for m in MODES]
    fig_or_ax.legend(handles=handles, frameon=False, **kw)


# ==================================================================== tabelas
def fmt(v, nd=0):
    """Número em português: vírgula decimal e espaço fino a separar os milhares."""
    if pd.isna(v):
        return '--'
    return f'{v:,.{nd}f}'.replace(',', 'MIL').replace('.', ',').replace('MIL', '\\,')


def fmt_p(p):
    if pd.isna(p):
        return '--'
    return '$<$0,001' if p < 0.001 else f'{p:.3f}'.replace('.', ',')


TABLE_HEAD = (r' & Modo & Throughput (req/s) & p50 (ms) & p95 (ms) & p99 (ms) & '
              r'Speedup [IC 95\%] & $p$ & $d$ \\')


def table_rows(desc, cmp, levels):
    """Linhas LaTeX: mediana [Q1–Q3] por condição + speedup de throughput vs platform (IC 95%), p e d."""
    lines = []
    for lvl in levels:
        for m in MODES:
            r = desc[(desc.level == lvl) & (desc['mode'] == m)].iloc[0]
            cells = [LEVEL_LABEL.get(lvl, str(lvl)) if m == 'platform' else '', LABEL[m]]
            # IQR só nas métricas principais (throughput e p99), para a tabela caber na página
            for col, iqr in (('throughput', True), ('p50_ms', False), ('p95_ms', False), ('p99_ms', True)):
                med = fmt(r[col + '_median'])
                cells.append(f"{med} [{fmt(r[col + '_q1'])}--{fmt(r[col + '_q3'])}]" if iqr else med)
            if m == 'platform':
                cells += ['--', '', '']
            else:
                c = get(cmp, lvl, m, 'platform', 'throughput')
                cells += [f"{fmt(c.ratio, 2)}$\\times$ [{fmt(c.ci_low, 2)}; {fmt(c.ci_high, 2)}]",
                          fmt_p(c.p_value), fmt(c.cohens_d, 0)]
            lines.append(' & '.join(cells) + r' \\')
        lines.append(r'\addlinespace')
    return lines[:-1]


def open_table(caption, label):
    # [p]: as tabelas largas ficam numa página só delas; assim não disputam espaço com as
    # figuras [H] (com uma tabela larga no topo, uma figura [H] pode transbordar da coluna)
    return [r'\begin{table*}[tp]', r'\centering', r'\footnotesize', r'\setlength{\tabcolsep}{4pt}',
            r'\caption{' + caption + '}', r'\label{' + label + '}',
            r'\begin{tabular}{llrrrrlrr}', r'\toprule']


def close_table(lines, path):
    lines += [r'\bottomrule', r'\end{tabular}', r'\end{table*}']
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')


def latex_table(desc, cmp, levels, level_title, caption, label, path):
    lines = open_table(caption, label) + [level_title + TABLE_HEAD, r'\midrule']
    close_table(lines + table_rows(desc, cmp, levels), path)


def latex_table_rq1(desc, cmp, levels, path):
    """Tabela da RQ1 com a largura de uma coluna: só medianas (o IQR está na legenda da Figura 3)."""
    lines = [r'\begin{table}[H]', r'\centering', r'\scriptsize', r'\setlength{\tabcolsep}{2pt}',
             r'\caption{RQ1: mediana das 10 repetições (Thr.: throughput em req/s; latências em ms). '
             r'Speedup: rácio das medianas de throughput face a platform, com IC 95\% por bootstrap; '
             r'$p$: Mann-Whitney U; $d$: Cohen.}',
             r'\label{tab:rq1}', r'\begin{tabular}{llrrrrlrr}', r'\toprule',
             r'VUs & Modo & Thr. & p50 & p95 & p99 & Speedup [IC 95\%] & $p$ & $d$ \\', r'\midrule']
    for lvl in levels:
        for m in MODES:
            r = desc[(desc.level == lvl) & (desc['mode'] == m)].iloc[0]
            cells = [str(lvl) if m == 'platform' else '', LABEL[m]]
            cells += [fmt(r[c + '_median']) for c in ('throughput', 'p50_ms', 'p95_ms', 'p99_ms')]
            if m == 'platform':
                cells += ['--', '', '']
            else:
                c = get(cmp, lvl, m, 'platform', 'throughput')
                cells += [f"{fmt(c.ratio, 2)}$\\times$ [{fmt(c.ci_low, 2)}; {fmt(c.ci_high, 2)}]",
                          fmt_p(c.p_value), fmt(c.cohens_d, 0)]
            lines.append(' & '.join(cells) + r' \\')
        lines.append(r'\addlinespace')
    lines = lines[:-1] + [r'\bottomrule', r'\end{tabular}', r'\end{table}']
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')


def latex_table_rq2(desc, cmp, path):
    """Os três fatores da RQ2 numa só tabela com a largura de uma coluna (só medianas, sem p95)."""
    names = (('latency', '(a) Distribuição do atraso do stub'),
             ('cpu', '(b) Trabalho de CPU por pedido'),
             ('calls', '(c) Chamadas ao stub por pedido'))
    lines = [r'\begin{table}[H]', r'\centering', r'\scriptsize', r'\setlength{\tabcolsep}{2pt}',
             r'\caption{RQ2, a 1000 clientes: mediana das 10 repetições; colunas como na Tabela~\ref{tab:rq1}.}',
             r'\label{tab:rq2}', r'\begin{tabular}{llrrrlrr}', r'\toprule',
             r'Nível & Modo & Thr. & p50 & p99 & Speedup [IC 95\%] & $p$ & $d$ \\']
    for name, title in names:
        lines += [r'\midrule', r'\multicolumn{8}{@{}l}{\textit{' + title + r'}} \\', r'\addlinespace[1pt]']
        d, c_ = desc[name], cmp[name]
        for lvl in SERIES[name][2]:
            for m in MODES:
                r = d[(d.level == lvl) & (d['mode'] == m)].iloc[0]
                cells = [LEVEL_LABEL.get(lvl, str(lvl)) if m == 'platform' else '', LABEL[m]]
                cells += [fmt(r[col + '_median']) for col in ('throughput', 'p50_ms', 'p99_ms')]
                if m == 'platform':
                    cells += ['--', '', '']
                else:
                    c = get(c_, lvl, m, 'platform', 'throughput')
                    cells += [f"{fmt(c.ratio, 2)}$\\times$ [{fmt(c.ci_low, 2)}; {fmt(c.ci_high, 2)}]",
                              fmt_p(c.p_value), fmt(c.cohens_d, 0)]
                lines.append(' & '.join(cells) + r' \\')
            lines.append(r'\addlinespace[1pt]')
        lines.pop()
    lines += [r'\bottomrule', r'\end{tabular}', r'\end{table}']
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')


def setup_table(path):
    f = sorted(glob.glob(os.path.join(RES, 'setup', 'setup_*.txt')))[-1]
    txt = open(f, encoding='utf-8').read()
    def field(name):
        for line in txt.splitlines():
            if line.startswith(name):
                return line.split(':', 1)[1].strip()
        return '?'
    java = [l.strip() for l in txt.splitlines() if 'openjdk version' in l or 'Runtime Environment' in l]
    rows = [
        ('Servidor (agregador + stub)', f"MacBook Pro {field('CPU')}, {field('Núcleos')}, {field('RAM')}, macOS {field('macOS')}"),
        ('JVM', f"{java[0] if java else '?'}; flags {field('Flags da JVM')}"),
        ('Framework', f"Spring Boot {field('Spring Boot')} (Tomcat, 200 threads), compilado para Java 21"),
        ('Gerador de carga', 'k6 2.3.0 em Windows 10 (Intel Core i5-10400F, 16 GB), máquina separada'),
        ('Rede', 'LAN doméstica: Windows por cabo, Mac por Wi-Fi'),
        ('Protocolo', '10 s de aquecimento em rampa + 30 s de medição; 10 repetições; ordem aleatória'),
    ]
    lines = [r'\begin{table}[t]', r'\centering', r'\small', r'\caption{Ambiente experimental.}',
             r'\label{tab:setup}', r'\begin{tabular}{lp{0.62\columnwidth}}', r'\toprule']
    lines += [f'{a} & {b} \\\\' for a, b in rows]
    lines += [r'\bottomrule', r'\end{tabular}', r'\end{table}']
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines).replace('%', r'\%').replace('_', r'\_') + '\n')
    return rows


def resources_table(res, path):
    """Threads do SO e CPU do agregador (medianas) por condição e modo."""
    lines = [r'\begin{table}[H]', r'\centering', r'\footnotesize', r'\setlength{\tabcolsep}{3pt}',
             r'\caption{Recursos do agregador (mediana das 10 repetições): threads do SO e CPU '
             r'(\% de um núcleo; o Mac tem 10). P, V, A: platform, virtual, async.}', r'\label{tab:resources}',
             r'\begin{tabular}{llrrrrrr}', r'\toprule',
             r' & & \multicolumn{3}{c}{Threads do SO} & \multicolumn{3}{c}{CPU (\%)} \\',
             r'\cmidrule(lr){3-5}\cmidrule(lr){6-8}',
             r'Série & Nível & P & V & A & P & V & A \\', r'\midrule']
    # só as linhas usadas no texto: RQ1 a 2000 VUs (CPU longe do limite), série de CPU e série de chamadas
    for name, title, only in (('rq1', 'RQ1 (VUs)', [2000]), ('cpu', 'CPU', None), ('calls', 'Chamadas', None)):
        _, key, levels, _ = SERIES[name]
        levels = only or levels
        g = res[name].groupby([key, 'mode'])[['aggregate_threads', 'aggregate_cpu']].median()
        for i, lvl in enumerate(levels):
            th = [fmt(g.loc[(lvl, m), 'aggregate_threads']) for m in MODES]
            cp = [fmt(g.loc[(lvl, m), 'aggregate_cpu']) for m in MODES]
            lines.append(' & '.join([title if i == 0 else '', LEVEL_LABEL.get(lvl, str(lvl))] + th + cp) + r' \\')
        lines.append(r'\addlinespace')
    lines[-1] = r'\bottomrule'
    lines += [r'\end{tabular}', r'\end{table}']
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')


# ======================================================================= main
def main():
    rng = np.random.default_rng(SEED)
    data, desc, cmp, res = {}, {}, {}, {}
    for name, (folder, key, levels, _) in SERIES.items():
        df = load_runs(folder)
        df[key] = df[key].astype(type(levels[0]))
        data[name] = df
        desc[name] = describe(df, key, levels)
        cmp[name] = compare(df, key, levels, rng)
        r = resources_per_run(folder)
        res[name] = df.merge(r, on='run_id', how='left')
        desc[name].to_csv(os.path.join(TAB, f'{name}_descriptive.csv'), index=False)
        cmp[name].to_csv(os.path.join(TAB, f'{name}_tests.csv'), index=False)
        res[name].groupby([key, 'mode'])[[c for c in r.columns if c != 'run_id']].median() \
            .round(1).to_csv(os.path.join(TAB, f'{name}_resources.csv'))

    rq1, lv1 = data['rq1'], SERIES['rq1'][2]
    S = desc['rq1'].query('level == 10')['p50_ms_median'].median() / 1000  # tempo de serviço (s)

    # ---- Fig. 1: throughput vs VUs
    fig, ax = plt.subplots(figsize=(3.4, 2.5))
    line_with_iqr(ax, desc['rq1'], 'throughput', lv1)
    xs = np.array([10, 2000])
    ax.plot(xs, xs / S, color='#9c9c9c', lw=0.9, ls='-.', label='Ideal ($N/S$)')
    ax.axhline(TOMCAT_THREADS / S, color='#9c9c9c', lw=0.9, ls=(0, (1, 2)))
    ax.text(12, TOMCAT_THREADS / S + 50, f'Limite platform: 200 threads / S ≈ {TOMCAT_THREADS / S:.0f} req/s',
            fontsize=7, color='#555')
    log_x(ax, lv1); ax.set_xlabel('Clientes concorrentes (VUs, escala log)'); ax.set_ylabel('Throughput (req/s)')
    ax.legend(frameon=False, loc='upper left'); style_ax(ax)
    save(fig, 'fig1_rq1_throughput')

    # Todas as figuras têm a largura de UMA coluna do artigo (3,4 in): quando há
    # vários painéis, ficam empilhados e a legenda vai por cima do primeiro.
    W = 3.4

    def legend_on_top(fig, handles=None, ncol=3):
        fig.tight_layout(h_pad=1.2)
        if handles is None:
            handles = [plt.Line2D([], [], color=STYLE[m]['color'], marker=STYLE[m]['marker'],
                                  ls=STYLE[m]['ls'], label=LABEL[m]) for m in MODES]
        fig.legend(handles=handles, frameon=False, loc='lower center', ncol=ncol,
                   bbox_to_anchor=(0.5, 1.0), fontsize=7.5)

    # ---- Fig. 2: p50 e p99 vs VUs, com o modelo de fila do platform
    fig, axes = plt.subplots(2, 1, figsize=(W, 4.2), sharex=True)
    n = np.linspace(10, 2000, 400)
    for ax, metric, title in zip(axes, ['p50_ms', 'p99_ms'], ['p50', 'p99']):
        line_with_iqr(ax, desc['rq1'], metric, lv1, scale=1000)
        ax.plot(n, np.maximum(S, n * S / TOMCAT_THREADS), color='#9c9c9c', lw=0.9, ls='-.')
        log_x(ax, lv1); ax.set_yscale('log'); style_ax(ax); plain_log_y(ax)
        ax.set_ylabel(f'Latência {title} (s, log)')
    axes[1].set_xlabel('Clientes concorrentes (VUs, escala log)')
    handles = [plt.Line2D([], [], color=STYLE[m]['color'], marker=STYLE[m]['marker'], ls=STYLE[m]['ls'],
                          label=LABEL[m]) for m in MODES]
    handles.append(plt.Line2D([], [], color='#9c9c9c', ls='-.', label='Modelo de fila'))
    legend_on_top(fig, handles, ncol=2)
    save(fig, 'fig2_rq1_latency')

    # ---- Fig. 3: boxplots do p99 a 500/1000/2000 VUs (um painel, escala log)
    hi = [500, 1000, 2000]
    fig, ax = plt.subplots(figsize=(W, 2.6))
    grouped_boxplots(ax, rq1, 'vus', hi, 'p99_ms', scale=1000)
    ax.set_yscale('log'); ax.set_ylim(1, 12); plain_log_y(ax); style_ax(ax)
    ax.set_xlabel('Clientes concorrentes (VUs)'); ax.set_ylabel('Latência p99 (s, log)')
    legend_on_top(fig)
    save(fig, 'fig3_rq1_p99_boxplots')

    # ---- Fig. 4: latência do stub (p50 e p99) com a referência teórica do stub
    lat, lvl_lat = data['latency'], SERIES['latency'][2]
    sigma, mean_ms, cap = 0.8, 1000.0, 8000.0
    mu = math.log(mean_ms) - sigma ** 2 / 2
    stub_ref = {  # quantis teóricos do atraso do stub (s), sem rede
        'p50_ms': {'fixed': 1.0, 'uniform': 1.0, 'tail': math.exp(mu) / 1000},
        'p99_ms': {'fixed': 1.0, 'uniform': 1.49, 'tail': min(cap, math.exp(mu + sigma * 2.3263)) / 1000},
    }
    fig, axes = plt.subplots(2, 1, figsize=(W, 4.4), sharex=True)
    for ax, metric, title in zip(axes, ['p50_ms', 'p99_ms'], ['p50', 'p99']):
        grouped_boxplots(ax, lat, 'latency_dist', lvl_lat, metric, scale=1000)
        for i, l in enumerate(lvl_lat):
            ax.hlines(stub_ref[metric][l], i - 0.45, i + 0.45, color='#555', lw=0.9, ls=(0, (2, 2)))
        ax.set_yscale('log'); style_ax(ax); plain_log_y(ax)
        ax.set_ylabel(f'Latência {title} (s, log)')
    axes[1].set_xlabel('Distribuição do atraso do stub (média 1 s)')
    handles = [plt.Line2D([], [], color=STYLE[m]['color'], marker=STYLE[m]['marker'], ls='', label=LABEL[m]) for m in MODES]
    handles.append(plt.Line2D([], [], color='#555', ls=(0, (2, 2)), label='Atraso do stub (teórico)'))
    legend_on_top(fig, handles, ncol=2)
    save(fig, 'fig4_rq2_latency')

    # ---- Fig. 5: speedup vs nível de CPU (H2)
    lvl_cpu = SERIES['cpu'][2]
    fig, axes = plt.subplots(2, 1, figsize=(W, 4.2), sharex=True)
    x = np.arange(len(lvl_cpu))
    for j, m in enumerate(['virtual', 'async']):
        thr = [get(cmp['cpu'], l, m, 'platform', 'throughput') for l in lvl_cpu]
        p99 = [get(cmp['cpu'], l, m, 'platform', 'p99_ms') for l in lvl_cpu]
        off = (j - 0.5) * 0.12
        s = STYLE[m]
        axes[0].errorbar(x + off, [c.ratio for c in thr],
                         yerr=[[c.ratio - c.ci_low for c in thr], [c.ci_high - c.ratio for c in thr]],
                         color=s['color'], marker=s['marker'], ls=s['ls'], lw=1.4, capsize=3)
        # p99: fator de redução = p99_platform / p99_modo (>1 = melhor), IC invertido
        axes[1].errorbar(x + off, [1 / c.ratio for c in p99],
                         yerr=[[1 / c.ratio - 1 / c.ci_high for c in p99], [1 / c.ci_low - 1 / c.ratio for c in p99]],
                         color=s['color'], marker=s['marker'], ls=s['ls'], lw=1.4, capsize=3)
    for ax, yl in zip(axes, ['Speedup de throughput', 'Redução do p99']):
        ax.axhline(1, color='#9c9c9c', lw=0.8)
        ax.set_ylim(bottom=0); style_ax(ax); ax.set_ylabel(f'{yl}\nvs platform (IC 95%)')
    axes[1].set_xticks(x, [LEVEL_LABEL[l] for l in lvl_cpu]); axes[1].set_xlabel('Trabalho de CPU por pedido')
    handles = [plt.Line2D([], [], color=STYLE[m]['color'], marker=STYLE[m]['marker'], ls=STYLE[m]['ls'],
                          label=LABEL[m]) for m in ('virtual', 'async')]
    legend_on_top(fig, handles, ncol=2)
    save(fig, 'fig5_rq2_cpu_speedup')

    # ---- Fig. 6: boxplots throughput e p99 por nível de CPU
    cpu = data['cpu']
    fig, axes = plt.subplots(2, 1, figsize=(W, 4.2), sharex=True)
    grouped_boxplots(axes[0], cpu, 'cpu_level', lvl_cpu, 'throughput')
    grouped_boxplots(axes[1], cpu, 'cpu_level', lvl_cpu, 'p99_ms', scale=1000)
    axes[0].set_ylabel('Throughput (req/s)'); axes[1].set_ylabel('Latência p99 (s)')
    axes[1].set_xlabel('Trabalho de CPU por pedido')
    for ax in axes:
        style_ax(ax)
    legend_on_top(fig)
    save(fig, 'fig6_rq2_cpu_boxplots')

    # ---- Fig. 7: recursos vs nº de chamadas (threads do SO em cima, RSS em baixo)
    rc, lvl_calls = res['calls'], SERIES['calls'][2]
    fig, axes = plt.subplots(2, 1, figsize=(W, 4.2), sharex=True)
    for ax, col, yl in zip(axes, ['aggregate_threads', 'aggregate_rss_mb'],
                           ['Threads do SO (agregador)', 'RSS (MB, agregador)']):
        grouped_boxplots(ax, rc, 'calls_per_request', lvl_calls, col)
        ax.set_ylabel(yl); style_ax(ax)
    axes[0].set_ylim(bottom=0)
    axes[1].set_xlabel('Chamadas ao stub por pedido (em paralelo)')
    legend_on_top(fig)
    save(fig, 'fig7_rq2_calls_resources')

    # ---- Tabelas LaTeX
    setup_rows = setup_table(os.path.join(TAB, 'tab1_setup.tex'))
    latex_table_rq1(desc['rq1'], cmp['rq1'], lv1, os.path.join(TAB, 'tab2_rq1.tex'))
    latex_table_rq2(desc, cmp, os.path.join(TAB, 'tab3_rq2.tex'))

    resources_table(res, os.path.join(TAB, 'tab4_resources.tex'))

    # ---- Resumo com os números-chave e os vereditos H1/H2
    lines = ['=== RESUMO ===', f'Tempo de serviço S (p50 a 10 VUs): {S:.3f} s', '',
             'Total de execuções: ' + ', '.join(f'{k}={len(v)}' for k, v in data.items()),
             'Execuções com erros: ' + ', '.join(f'{k}={(v.error_rate > 0).sum()}' for k, v in data.items()), '',
             '--- H1 (virtual/async > platform em throughput E p99, p<0,05, IC do lado previsto) ---']
    for l in lv1:
        for m in ('virtual', 'async'):
            t = get(cmp['rq1'], l, m, 'platform', 'throughput'); p = get(cmp['rq1'], l, m, 'platform', 'p99_ms')
            ok = t.p_value < .05 and t.ci_low > 1 and p.p_value < .05 and p.ci_high < 1
            bad = (t.p_value < .05 and t.ci_high < 1) or (p.p_value < .05 and p.ci_low > 1)
            # pp1 8.3: significância estatística != relevância prática (limiar: 5%)
            trivial = abs(t.ratio - 1) < PRACTICAL and abs(p.ratio - 1) < PRACTICAL
            verdict = ('sem diferença relevante (<5%)' if trivial else
                       'APOIADA' if ok else 'CONTRARIADA' if bad else 'inconclusiva')
            lines.append(f'{l:>5} VUs {m:<8} thr {t.ratio:.2f}x [{t.ci_low:.2f},{t.ci_high:.2f}] p={t.p_value:.2g} | '
                         f'p99 {p.ratio:.2f}x [{p.ci_low:.2f},{p.ci_high:.2f}] p={p.p_value:.2g} -> {verdict}')
    lines += ['', '--- H2 (speedup de throughput vs platform diminui com o CPU) ---']
    for m in ('virtual', 'async'):
        cs = [get(cmp['cpu'], l, m, 'platform', 'throughput') for l in lvl_cpu]
        dec = cs[2].ci_high < cs[0].ci_low
        lines.append(f'{m}: ' + ' | '.join(f'{LEVEL_LABEL[l]} {c.ratio:.2f}x [{c.ci_low:.2f},{c.ci_high:.2f}]' for l, c in zip(lvl_cpu, cs))
                     + f' -> {"APOIADA (IC alto < IC nenhum)" if dec else "não confirmada"}')
    lines += ['', '--- virtual vs async (p<0,05 em throughput ou p99) ---']
    for name, (_, key, levels, _) in SERIES.items():
        for l in levels:
            t = get(cmp[name], l, 'virtual', 'async', 'throughput'); p = get(cmp[name], l, 'virtual', 'async', 'p99_ms')
            if t.p_value < .05 or p.p_value < .05:
                lines.append(f'{name} {l}: thr {t.ratio:.3f} p={t.p_value:.2g} | p99 {p.ratio:.3f} [{p.ci_low:.2f},{p.ci_high:.2f}] p={p.p_value:.2g}')
    lines += ['', '--- Recursos (medianas por execução; CPU em % de 1 núcleo; GC na janela de 30 s) ---']
    for name, (_, key, levels, _) in SERIES.items():
        g = res[name].groupby([key, 'mode'])[['aggregate_threads', 'aggregate_rss_mb', 'aggregate_heap_mb', 'aggregate_cpu',
                                                'stub_cpu', 'aggregate_gc_count', 'aggregate_gc_time_ms']].median().round(1)
        lines += [f'[{name}]', g.to_string(), '']
    lines += ['--- Setup ---'] + [f'{a}: {b}' for a, b in setup_rows]
    with open(os.path.join(OUT, 'summary.txt'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    print(f'\nFiguras: {FIG}\nTabelas: {TAB}')


if __name__ == '__main__':
    main()
