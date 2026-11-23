"""Verifica a aderência da UI do WinGNRE à camada de marca do design system.

Existe pelo mesmo motivo do `verificar_design.py` do kernel: **aderência a design
system se confere por script, não por opinião**. Cada checagem abaixo nasceu de um
defeito concreto — e a lista cresce assim, não por zelo.

Uso:  python scripts/verificar_design.py
Sai com 1 quando alguma checagem falha (serve para o portão de deploy).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
STATIC = RAIZ / "app" / "static" / "css"
TEMPLATES = RAIZ / "app" / "templates"

# O console do Windows abre em cp1252 e o verificador imprime acento e seta.
# Sem isto, a checagem morre no print — e um verificador que estoura não avisa
# de nada. `errors="replace"` garante que continue mesmo em terminal exótico.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):  # pragma: no cover
    pass

ACHADOS: list[tuple[bool, str, str]] = []


def verificar(ok: bool, titulo: str, detalhe: str = "") -> bool:
    ACHADOS.append((bool(ok), titulo, detalhe))
    print(f"  {'OK   ' if ok else 'FALHA'} {titulo}" + (f"  -> {detalhe}" if detalhe and not ok else ""))
    return bool(ok)


# ------------------------------------------------------------------ contraste
def _canais(cor: str) -> tuple[float, float, float, float]:
    cor = cor.strip()
    if cor.startswith("rgba"):
        partes = [p.strip() for p in re.findall(r"[0-9.]+", cor)]
        return float(partes[0]), float(partes[1]), float(partes[2]), float(partes[3])
    if cor.startswith("#"):
        valor = cor.lstrip("#")
        if len(valor) == 3:
            valor = "".join(c * 2 for c in valor)
        return (int(valor[0:2], 16), int(valor[2:4], 16), int(valor[4:6], 16), 1.0)
    raise ValueError(f"cor nao suportada: {cor}")


def _sobre(tinta: str, fundo: str) -> tuple[int, int, int]:
    """Compõe a tinta (possivelmente translúcida) sobre o fundo."""
    r, g, b, alfa = _canais(tinta)
    fr, fg, fb = _canais(fundo)[:3]
    return (
        round(alfa * r + (1 - alfa) * fr),
        round(alfa * g + (1 - alfa) * fg),
        round(alfa * b + (1 - alfa) * fb),
    )


def _luminancia(rgb: tuple[int, int, int]) -> float:
    def canal(v: float) -> float:
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (canal(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contraste(tinta: str, fundo: str) -> float:
    a = _luminancia(_sobre(tinta, fundo))
    b = _luminancia(_sobre(fundo, "#FFFFFF"))
    claro, escuro = max(a, b), min(a, b)
    return (claro + 0.05) / (escuro + 0.05)


def _token(nome: str) -> str:
    achado = re.search(rf"{re.escape(nome)}:\s*([^;]+);", TOKENS)
    return achado.group(1).strip() if achado else ""


def _sem_comentarios_css(texto: str) -> str:
    """Remove `/* ... */` antes de caçar cor solta.

    Sem isto, uma cor citada **na explicação** do CSS conta como uso — foi o que
    aconteceu com o comentário do `stat-icon` (citava o `#f59e0b` que saiu do
    HTML). Comentário não pinta nada.
    """
    return re.sub(r"/\*.*?\*/", " ", texto, flags=re.S)


def _sem_comentarios_jinja(texto: str) -> str:
    """Remove `{# ... #}` antes de varrer tags HTML.

    A mesma armadilha já tinha aparecido no kernel: um `<img src="...">` escrito
    dentro de um comentário de template era lido como imagem sem `alt`.
    """
    return re.sub(r"\{#.*?#\}", " ", texto, flags=re.S)


def main() -> int:
    global TOKENS
    TOKENS = (STATIC / "tokens.css").read_text(encoding="utf-8")
    app_css = (STATIC / "app.css").read_text(encoding="utf-8")
    marca = (STATIC / "marca.css").read_text(encoding="utf-8")
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    dashboard = (TEMPLATES / "dashboard.html").read_text(encoding="utf-8")
    login = (TEMPLATES / "auth" / "login.html").read_text(encoding="utf-8")

    # ---------------------------------------------------- A. tokens carregados
    print("\nA. A marca é carregada, e na ordem certa")
    pos_tokens = base.find("css/tokens.css")
    pos_app = base.find("css/app.css")
    pos_marca = base.find("css/marca.css")
    verificar(0 <= pos_tokens < pos_app < pos_marca,
              "base.html carrega tokens → app → marca, nesta ordem",
              f"tokens={pos_tokens} app={pos_app} marca={pos_marca}")
    verificar(base.find("bootstrap.min.css") < pos_tokens,
              "o Bootstrap entra antes, para a marca poder vencê-lo sem !important")

    # --------------------------------------------- B. paleta legada nos tokens
    print("\nB. A paleta legada aponta para os tokens (um valor, um lugar)")
    bloco_raiz = re.search(r":root\s*\{(.*?)\}", app_css, re.S)
    raiz = bloco_raiz.group(1) if bloco_raiz else ""
    verificar("--gnre-primary: var(--brand-800)" in raiz,
              "as variáveis --gnre-* derivam da marca", raiz[:80])
    verificar(not re.search(r"--gnre-[a-z-]+:\s*#[0-9a-fA-F]{6}", raiz),
              "nenhuma cor fixa sobrou no :root do app.css")

    # ------------------------------------------------------ C. sem cor solta
    print("\nC. A camada de marca não inventa cor")
    cores_soltas = re.findall(r"(?:color|background|border-color):\s*(#[0-9a-fA-F]{3,6})",
                            _sem_comentarios_css(marca))
    permitidas = {"#fff", "#ffffff"}
    soltas = [c for c in cores_soltas if c.lower() not in permitidas]
    verificar(not soltas, "marca.css usa tokens (só #fff é literal)", ", ".join(soltas[:5]))

    # ------------------------------------------------------------- D. Bento
    print("\nD. Bento organiza informação (não é vitrine)")
    verificar(".dg-bento" in marca and "grid-template-columns" in marca,
              "a grade do Bento é CSS Grid")
    verificar(re.search(r"\.dg-bento\s*>\s*\*:first-child\s*\{[^}]*grid-column:\s*span\s*2", marca) is not None,
              "um bloco ocupa dois quarteirões (assimetria intencional)")
    verificar('class="dg-bento"' in dashboard,
              "o dashboard usa o Bento nos indicadores")
    verificar(re.search(r"@media \(max-width: 640px\)[\s\S]{0,400}?\.dg-bento\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\)", marca) is not None,
              "no celular o Bento vira uma coluna")

    # ------------------------------------------------- E. acentos do §16
    print("\nE. Neoconstrutivismo contido (§16)")
    verificar("font-variant-numeric: tabular-nums" in marca,
              "número grande com algarismos tabulares (não dança ao atualizar)")
    verificar(re.search(r"box-shadow:\s*4px 4px 0", marca) is not None,
              "sombra curta e chapada (bloco), não vidro flutuante")
    # Teto: 6 das ocorrências são as utilidades `.bg-*`/`.text-*` do Bootstrap,
    # que já vêm com `!important` — para vencê-las sem editar template não há
    # outro caminho. Folga pequena para não virar hábito.
    verificar(_sem_comentarios_css(marca).count("!important") <= 8,
              "a marca vence por ordem de cascata, não por !important",
              f"{_sem_comentarios_css(marca).count('!important')} ocorrência(s)")

    # ------------------------------------------------- F. anti-padrões
    print("\nF. Nada de catálogo onde não é catálogo")
    shell = base + dashboard
    for marca_proibida in ("class=\"hero", "buscaglobal", "product-card", "dg-hero"):
        verificar(marca_proibida not in shell,
                  f"o shell não tem '{marca_proibida}'")
    verificar("style=\"" not in base and "style=\"" not in dashboard,
              "shell e dashboard sem estilo inline",
              f"base={base.count('style=')} dashboard={dashboard.count('style=')}")
    imagens = re.findall(r"<img\b[^>]*>",
                       _sem_comentarios_jinja(base + dashboard + login))
    verificar(all("alt=" in img for img in imagens), f"{len(imagens)} imagem(ns), todas com alt")

    # --------------------------------------------------------- G. contraste
    print("\nG. Contraste medido (WCAG AA: 4,5:1 texto, 3:1 gráfico)")
    fundo_sidebar = _token("--brand-900")
    for rotulo, tinta, fundo, minimo in (
        ("link da sidebar", "rgba(255, 255, 255, 0.82)", fundo_sidebar, 4.5),
        ("seção da sidebar", "rgba(255, 255, 255, 0.62)", fundo_sidebar, 3.0),
        ("título da topbar", _token("--brand-800"), _token("--surface"), 4.5),
        ("rótulo do indicador", _token("--ink-700"), _token("--surface"), 4.5),
        ("número do indicador", _token("--brand-900"), _token("--surface"), 4.5),
        ("rótulo do destaque", "rgba(255, 255, 255, 0.82)", fundo_sidebar, 4.5),
    ):
        razao = contraste(tinta, fundo)
        verificar(razao >= minimo, f"{rotulo} passa ({razao:.2f}:1, mínimo {minimo})")

    # Ícone sobre o próprio tint e glifo sobre o acento da marca: mínimo
    # gráfico é 3:1. O --warning puro media 2,68:1 e o #003B55 sobre #2789AA,
    # 2,99:1 — os dois reprovavam (medido em 20/10/2026).
    tint_atencao = _sobre("rgba(200, 138, 25, 0.12)", _token("--surface"))
    razao_icone = contraste(_token("--warning-forte"), "#%02X%02X%02X" % tint_atencao)
    verificar(razao_icone >= 3.0, f"ícone de atenção legível no tint ({razao_icone:.2f}:1)")
    razao_glifo = contraste("#FFFFFF", _token("--brand-500"))
    verificar(razao_glifo >= 3.0, f"glifo da marca legível no acento ({razao_glifo:.2f}:1)")
    razao_pagina = contraste(_token("--ink-700"), _token("--surface"))
    verificar(razao_pagina >= 4.5,
              f"página desabilitada legível ({razao_pagina:.2f}:1 no lugar de 2,01:1)")

    # Ícones do dashboard: A PLACA É SÓLIDA. Com fundo translúcido o contraste
    # do glifo depende do que está atrás — sobre o bloco escuro do Bento ele
    # desaparecia (o usuário viu: "os backgrounds estão com transparência, por
    # isso o dashboard está com falta de contraste"). Em 20/10/2026 o `ok` media
    # 4,06:1 e o `info`, 4,31:1 mesmo sobre branco; hoje ficam acima de 4,5.
    PLACAS = re.findall(r"\.stat-icon--[a-z]+\s*\{[^}]*\}", marca)
    com_alfa = [r for r in PLACAS if "rgba(" in r or "-tint" in r]
    verificar(not com_alfa, "a placa do ícone é sólida (sem rgba nem -tint)",
              ", ".join(r[:40] for r in com_alfa))

    for nome, tinta, placa in (
        ("marca", _token("--brand-800"), _token("--brand-soft")),
        ("atencao", _token("--warning-forte"), _token("--warning-soft")),
        ("ok", _token("--success-forte"), _token("--success-soft")),
        ("info", _token("--brand-800"), _token("--brand-soft")),
        ("neutro", _token("--ink-700"), _token("--surface-soft")),
        ("erro", _token("--error-forte"), _token("--error-soft")),
    ):
        razao = contraste(tinta, placa)
        verificar(razao >= 4.5, f"ícone {nome} legível na placa sólida ({razao:.2f}:1)")

    # Botão e faixa com a MESMA cor: `btn-success` do Bootstrap era #28a745 e
    # `bg-success` virou o token — dois verdes para o mesmo padrão.
    for nome, tinta, fundo in (
        ("primary", "#FFFFFF", _token("--brand-800")),
        ("success", "#FFFFFF", _token("--success")),
        ("info", "#FFFFFF", _token("--brand-700")),
        ("warning", _token("--ink-900"), _token("--warning")),
        ("danger", "#FFFFFF", _token("--error")),
    ):
        razao = contraste(tinta, fundo)
        verificar(razao >= 4.5, f"botão {nome} legível ({razao:.2f}:1)")

    # Cores utilitárias do Bootstrap congeladas nos tokens (tela de Integração).
    for rotulo, tinta, fundo in (
        ("bg-info com texto branco", "#FFFFFF", _token("--brand-700")),
        ("bg-success com texto branco", "#FFFFFF", _token("--success")),
        ("bg-warning com texto escuro", _token("--ink-900"), _token("--warning")),
    ):
        razao = contraste(tinta, fundo)
        verificar(razao >= 4.5, f"{rotulo} ({razao:.2f}:1)")

    # -------------------------------------------------------- H. responsivo
    print("\nH. Responsividade tratada por ponto de quebra")
    for largura in ("1199.98px", "991.98px", "640px"):
        verificar(f"max-width: {largura}" in marca, f"existe a recomposição em {largura}")
    verificar("var(--alvo-minimo)" in marca, "alvo de toque de 44px nos controles")
    verificar("prefers-reduced-motion" in marca, "movimento reduzido respeitado")
    verificar(":focus-visible" in marca, "foco sempre visível")

    # ------------------------------------------------------------ resultado
    falhas = [t for ok, t, _ in ACHADOS if not ok]
    print("\n" + "=" * 68)
    print(f"{len(ACHADOS) - len(falhas)}/{len(ACHADOS)} verificacoes de design passaram")
    if falhas:
        print("\nFALHARAM:")
        for titulo in falhas:
            print(f"  - {titulo}")
    print("=" * 68)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
