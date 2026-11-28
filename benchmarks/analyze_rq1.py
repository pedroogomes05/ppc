"""Análise da RQ1 (série final).

Lê um JSON por execução em results/rq1_final/ e produz:
  1. Tabela descritiva: mediana e IQR (Q1-Q3) de throughput e p99 por modo e VUs
     (também média e desvio-padrão, como recomendado nas aulas).
  2. Gráficos: curvas de escalabilidade (throughput e p99 vs VUs, mediana + IQR)
     e boxplots do p99 por nível de VUs.
  3. Mann-Whitney U (bilateral) para cada par de modos em cada nível de VUs.
  4. Tamanho do efeito: rácio das medianas ("speedup") com IC 95% por bootstrap.
  5. Veredito sobre a H1 por nível de VUs.

Uso:  python analyze_rq1.py [série]     (por omissão: rq1; ex.: rq1_final = série de 5 repetições)
Requer: pandas, numpy, matplotlib, scipy
"""

import json
import os
import sys

import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import pandas as pd
from scipy.stats import mannwhitneyu

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SERIES = sys.argv[1] if len(sys.argv) > 1 else 'rq1'
RAW_DIR = os.path.join(BASE_DIR, 'results', SERIES)
OUT_DIR = os.path.join(RAW_DIR, 'analysis')
FIG_DIR = os.path.join(BASE_DIR, 'results', 'figures', SERIES)
os.makedirs(OUT_DIR, exist_ok=True)
os.makedirs(FIG_DIR, exist_ok=True)

ALPHA = 0.05
N_BOOTSTRAP = 10_000
SEED = 42  # semente fixa: o bootstrap é reprodutível

MODES = ['platform', 'virtual', 'async']
MODE_STYLE = {
    'platform': {'color': '#f47230', 'marker': 'o', 'linestyle': '-', 'label': 'Platform threads'},
    'virtual': {'color': '#257de0', 'marker': 's', 'linestyle': '--', 'label': 'Virtual threads'},
    'async': {'color': '#00b894', 'marker': '^', 'linestyle': ':', 'label': 'Async (CompletableFuture)'},
}
# (A, B): o rácio é mediana(A) / mediana(B)
PAIRS = [('virtual', 'platform'), ('async', 'platform'), ('virtual', 'async')]
METRICS = {'throughput': 'Throughput (req/s)', 'p99_ms': 'Latência p99 (ms)'}


def load_results() -> pd.DataFrame:
    rows = []
    for name in sorted(os.listdir(RAW_DIR)):
        if name.endswith('.json') and '_vus' in name:
            with open(os.path.join(RAW_DIR, name), encoding='utf-8') as f:
                rows.append(json.load(f))
    if not rows:
        raise FileNotFoundError(f'Sem resultados em {RAW_DIR}')
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 1. Descritiva
def descriptive_table(df: pd.DataFrame) -> pd.DataFrame:
    def q1(x): return x.quantile(0.25)
    def q3(x): return x.quantile(0.75)

    table = (df.groupby(['vus', 'mode'])
               .agg(runs=('throughput', 'size'),
                    throughput_median=('throughput', 'median'),
                    throughput_q1=('throughput', q1),
                    throughput_q3=('throughput', q3),
                    throughput_mean=('throughput', 'mean'),
                    throughput_std=('throughput', 'std'),
                    p99_median=('p99_ms', 'median'),
                    p99_q1=('p99_ms', q1),
                    p99_q3=('p99_ms', q3),
                    p99_mean=('p99_ms', 'mean'),
                    p99_std=('p99_ms', 'std'),
                    p50_median=('p50_ms', 'median'),
                    error_rate_median=('error_rate', 'median'))
               .reset_index())
    table['mode'] = pd.Categorical(table['mode'], MODES, ordered=True)
    return table.sort_values(['vus', 'mode']).round(2)


# ------------------------------------------------------- 3 + 4. Testes e efeito
def bootstrap_ratio_ci(a, b, rng):
    """IC 95% (percentil) para mediana(a)/mediana(b), reamostrando cada grupo."""
    a, b = np.asarray(a), np.asarray(b)
    ra = rng.choice(a, size=(N_BOOTSTRAP, a.size), replace=True)
    rb = rng.choice(b, size=(N_BOOTSTRAP, b.size), replace=True)
    ratios = np.median(ra, axis=1) / np.median(rb, axis=1)
    return np.percentile(ratios, [2.5, 97.5])


def statistical_tests(df: pd.DataFrame) -> pd.DataFrame:
    rng = np.random.default_rng(SEED)
    rows = []
    for vus in sorted(df['vus'].unique()):
        level = df[df['vus'] == vus]
        for metric in METRICS:
            for a_mode, b_mode in PAIRS:
                a = level.loc[level['mode'] == a_mode, metric].to_numpy()
                b = level.loc[level['mode'] == b_mode, metric].to_numpy()
                # Mann-Whitney U bilateral; scipy usa o teste exato quando não
                # há empates e a aproximação normal quando há.
                u, p = mannwhitneyu(a, b, alternative='two-sided')
                ratio = np.median(a) / np.median(b)
                lo, hi = bootstrap_ratio_ci(a, b, rng)
                rows.append({
                    'vus': vus, 'metric': metric, 'A': a_mode, 'B': b_mode,
                    'median_A': round(float(np.median(a)), 2),
                    'median_B': round(float(np.median(b)), 2),
                    'ratio_A_over_B': round(float(ratio), 3),
                    'ci95_low': round(float(lo), 3),
                    'ci95_high': round(float(hi), 3),
                    'U': float(u), 'p_value': round(float(p), 4),
                    'significant': p < ALPHA,
                })
    return pd.DataFrame(rows)


# ------------------------------------------------------------------- 5. H1
def h1_verdict(tests: pd.DataFrame) -> pd.DataFrame:
    """H1: virtual e async têm MAIOR throughput e MENOR p99 do que platform.

    Apoiada     -> diferença significativa nas duas métricas, no sentido previsto,
                   e IC do rácio inteiramente do lado previsto (>1 throughput, <1 p99).
    Contrariada -> diferença significativa no sentido oposto.
    Inconclusiva-> caso contrário.
    """
    rows = []
    for vus in sorted(tests['vus'].unique()):
        for mode in ('virtual', 'async'):
            sel = tests[(tests['vus'] == vus) & (tests['A'] == mode) & (tests['B'] == 'platform')]
            thr = sel[sel['metric'] == 'throughput'].iloc[0]
            lat = sel[sel['metric'] == 'p99_ms'].iloc[0]
            better = (thr['significant'] and thr['ci95_low'] > 1 and
                      lat['significant'] and lat['ci95_high'] < 1)
            worse = ((thr['significant'] and thr['ci95_high'] < 1) or
                     (lat['significant'] and lat['ci95_low'] > 1))
            verdict = 'apoiada' if better else ('contrariada' if worse else 'inconclusiva')
            rows.append({'vus': vus, 'mode_vs_platform': mode,
                         'throughput_ratio': thr['ratio_A_over_B'], 'throughput_p': thr['p_value'],
                         'p99_ratio': lat['ratio_A_over_B'], 'p99_p': lat['p_value'],
                         'H1': verdict})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 2. Gráficos
def style_axes(ax):
    ax.spines[['top', 'right']].set_visible(False)
    ax.grid(axis='y', color='#e6e6e6', linewidth=0.8)
    ax.set_axisbelow(True)


def plot_scalability(table: pd.DataFrame, metric: str, ylabel: str, filename: str):
    fig, ax = plt.subplots(figsize=(7, 4.2))
    for mode in MODES:
        s = MODE_STYLE[mode]
        rows = table[table['mode'] == mode].sort_values('vus')
        med = rows[f'{metric}_median']
        err = [med - rows[f'{metric}_q1'], rows[f'{metric}_q3'] - med]
        ax.errorbar(rows['vus'], med, yerr=err, color=s['color'], marker=s['marker'],
                    markersize=7, linewidth=2, linestyle=s['linestyle'], capsize=4,
                    label=s['label'])
    ax.set_xscale('log')
    ax.set_xticks(sorted(table['vus'].unique()))
    ax.xaxis.set_major_formatter(ticker.ScalarFormatter())
    ax.xaxis.set_minor_locator(ticker.NullLocator())
    ax.set_xlabel('Utilizadores virtuais concorrentes (escala log)')
    ax.set_ylabel(ylabel)
    ax.legend(frameon=False)
    style_axes(ax)
    fig.tight_layout()
    fig.savefig(os.path.join(FIG_DIR, filename), dpi=200)
    plt.close(fig)


def plot_boxplots(df: pd.DataFrame, metric: str, ylabel: str, filename: str):
    levels = sorted(df['vus'].unique())
    fig, axes = plt.subplots(1, len(levels), figsize=(3 * len(levels), 3.8))
    rng = np.random.default_rng(SEED)
    for ax, vus in zip(axes, levels):
        data = [df[(df['vus'] == vus) & (df['mode'] == m)][metric].to_numpy() for m in MODES]
        bp = ax.boxplot(data, widths=0.55, patch_artist=True, showfliers=False,
                        medianprops={'color': '#1a1a1a', 'linewidth': 1.5})
        for patch, mode in zip(bp['boxes'], MODES):
            patch.set_facecolor(MODE_STYLE[mode]['color'])
            patch.set_alpha(0.35)
            patch.set_edgecolor(MODE_STYLE[mode]['color'])
        # Pontos individuais (n=5): mostram cada repetição.
        for i, (values, mode) in enumerate(zip(data, MODES), start=1):
            x = i + rng.uniform(-0.12, 0.12, size=values.size)
            ax.scatter(x, values, s=18, color=MODE_STYLE[mode]['color'],
                       marker=MODE_STYLE[mode]['marker'], zorder=3)
        ax.set_xticks([1, 2, 3], ['platform', 'virtual', 'async'], rotation=30)
        ax.set_title(f'{vus} VUs')
        style_axes(ax)
    axes[0].set_ylabel(ylabel)
    fig.tight_layout()
    fig.savefig(os.path.join(FIG_DIR, filename), dpi=200)
    plt.close(fig)


def main():
    df = load_results()
    print(f'{len(df)} execuções carregadas de {RAW_DIR}')
    counts = df.groupby(['mode', 'vus']).size()
    print('Repetições por condição:', sorted(set(counts)))

    table = descriptive_table(df)
    tests = statistical_tests(df)
    h1 = h1_verdict(tests)

    table.to_csv(os.path.join(OUT_DIR, 'descriptive.csv'), index=False)
    tests.to_csv(os.path.join(OUT_DIR, 'mann_whitney_effect_size.csv'), index=False)
    h1.to_csv(os.path.join(OUT_DIR, 'h1_verdict.csv'), index=False)

    plot_scalability(table, 'throughput', METRICS['throughput'], 'throughput_vs_vus.png')
    plot_scalability(table, 'p99', METRICS['p99_ms'], 'p99_vs_vus.png')
    plot_boxplots(df, 'throughput', METRICS['throughput'], 'boxplot_throughput.png')
    plot_boxplots(df, 'p99_ms', METRICS['p99_ms'], 'boxplot_p99.png')

    pd.set_option('display.width', 200)
    pd.set_option('display.max_columns', 30)
    print('\n=== Descritiva (mediana [Q1-Q3]) ===')
    print(table[['vus', 'mode', 'throughput_median', 'throughput_q1', 'throughput_q3',
                 'p99_median', 'p99_q1', 'p99_q3', 'error_rate_median']].to_string(index=False))
    print('\n=== Mann-Whitney U + rácio das medianas (IC 95% bootstrap) ===')
    print(tests.to_string(index=False))
    print('\n=== H1 ===')
    print(h1.to_string(index=False))
    print(f'\nTabelas em {OUT_DIR}\nFiguras em {FIG_DIR}')


if __name__ == '__main__':
    main()
