"""CSS global de GeoCube Migration.

Injecte un style coherent light/dark sur toutes les pages. L'injection est
idempotente par run Streamlit (ne reinjecte pas si deja fait dans la session).

Palette : primaire `#1f6feb` (defini aussi dans .streamlit/config.toml), 4
etats semantiques (success/warning/error/info), neutres (gris).

Principes :
- Sans surcharge decorative : pas d'ombre lourde, pas de gradient.
- Hierarchie lisible (titres, cartes, badges).
- Accessible : contrastes WCAG AA, focus visible.
"""
from __future__ import annotations

import streamlit as st

_SENTINEL = "_geocube_css_injected"

_CSS = """
<style>
/* ----- Variables de theme ----- */
:root {
    --gc-primary: #1f6feb;
    --gc-primary-50: rgba(31, 111, 235, 0.08);
    --gc-success: #1a7f37;
    --gc-success-bg: rgba(26, 127, 55, 0.10);
    --gc-warning: #9a6700;
    --gc-warning-bg: rgba(154, 103, 0, 0.10);
    --gc-error: #cf222e;
    --gc-error-bg: rgba(207, 34, 46, 0.10);
    --gc-info: #0969da;
    --gc-info-bg: rgba(9, 105, 218, 0.10);
    --gc-neutral: #57606a;
    --gc-neutral-bg: rgba(87, 96, 106, 0.08);
    --gc-border: #d0d7de;
    --gc-radius: 8px;
}

/* ----- Typographie plus posee ----- */
h1, h2, h3 { letter-spacing: -0.01em; }
h1 { font-weight: 600; }
h2 { font-weight: 600; margin-top: 1.5rem; }
h3 { font-weight: 600; }

/* ----- Boutons : coins arrondis uniformes, hover discret ----- */
button[kind="primary"],
button[kind="secondary"],
.stButton > button {
    border-radius: var(--gc-radius) !important;
    font-weight: 500 !important;
    transition: background-color 120ms ease, box-shadow 120ms ease;
}

/* ----- Metrics : carte sobre avec bordure ----- */
[data-testid="stMetric"] {
    background: #ffffff;
    border: 1px solid var(--gc-border);
    border-radius: var(--gc-radius);
    padding: 0.75rem 1rem;
}

/* ----- Dataframes : moins de bruit visuel ----- */
[data-testid="stDataFrame"] {
    border-radius: var(--gc-radius);
}

/* ----- Expanders : bordure douce ----- */
[data-testid="stExpander"] {
    border: 1px solid var(--gc-border);
    border-radius: var(--gc-radius);
}

/* ----- Badges de statut GeoCube (composant custom) ----- */
.gc-badge {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.15rem 0.6rem;
    border-radius: 999px;
    font-size: 0.82rem;
    font-weight: 500;
    line-height: 1.4;
    white-space: nowrap;
}
.gc-badge--success { color: var(--gc-success); background: var(--gc-success-bg); }
.gc-badge--warning { color: var(--gc-warning); background: var(--gc-warning-bg); }
.gc-badge--error   { color: var(--gc-error);   background: var(--gc-error-bg); }
.gc-badge--info    { color: var(--gc-info);    background: var(--gc-info-bg); }
.gc-badge--neutral { color: var(--gc-neutral); background: var(--gc-neutral-bg); }
.gc-badge--running { color: var(--gc-primary); background: var(--gc-primary-50); }

.gc-badge__dot {
    width: 0.5rem;
    height: 0.5rem;
    border-radius: 50%;
    background: currentColor;
    display: inline-block;
    flex-shrink: 0;
}
.gc-badge--running .gc-badge__dot {
    animation: gc-pulse 1.4s ease-in-out infinite;
}
@keyframes gc-pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.4; }
}

/* ----- Cartes de stat (alternative a st.metric groupees) ----- */
.gc-card {
    background: #ffffff;
    border: 1px solid var(--gc-border);
    border-radius: var(--gc-radius);
    padding: 0.9rem 1.1rem;
}
.gc-card__label {
    font-size: 0.8rem;
    color: var(--gc-neutral);
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.02em;
}
.gc-card__value {
    font-size: 1.6rem;
    font-weight: 600;
    color: #1f2328;
    margin-top: 0.2rem;
}
.gc-card__hint {
    font-size: 0.8rem;
    color: var(--gc-neutral);
    margin-top: 0.1rem;
}

/* ----- Section header : titre + sous-titre aligne ----- */
.gc-section {
    margin: 1rem 0 0.4rem 0;
}
.gc-section__title {
    font-size: 1.15rem;
    font-weight: 600;
    color: #1f2328;
}
.gc-section__subtitle {
    font-size: 0.9rem;
    color: var(--gc-neutral);
    margin-top: 0.15rem;
}

/* ----- Sidebar : titre app plus distinct, nav condensee ----- */
[data-testid="stSidebar"] {
    border-right: 1px solid var(--gc-border);
}

/* Theme sombre : ajustements de surface */
@media (prefers-color-scheme: dark) {
    .gc-card,
    [data-testid="stMetric"] {
        background: #161b22;
    }
    .gc-card__value { color: #e6edf3; }
}
</style>
"""


def inject_global_css() -> None:
    """Injecte le CSS global une seule fois par session Streamlit.

    Idempotent : marque dans `st.session_state` pour ne pas spammer les
    reruns. Le CSS est leger (~2 KB) donc l'injection est peu couteuse mais
    inutile si deja faite.
    """
    if st.session_state.get(_SENTINEL):
        return
    st.markdown(_CSS, unsafe_allow_html=True)
    st.session_state[_SENTINEL] = True
