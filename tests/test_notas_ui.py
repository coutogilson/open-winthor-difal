"""Contrato automatizado de UI/UX da lista de notas (/notas) e dos modais da tela.

A régua é a mesma do `verificar_design.py`: **medir, não opinar**. Cada teste
abaixo nasceu de um defeito real ou de uma decisão explícita do usuário:

  A. ordem das colunas e ordem dos VALORES — "Ajustar a ordem: Difal > FCP >
     Valor da Nota (em vez de Total)" (24/10/2026);
  B. moeda em pt-BR (a tela mostrava "R$ 2.94", com ponto e quebrando a linha);
  C. ganchos que o JS da tela usa (ids, classes, `data-label="Ações"`) — a
     listagem é compacta, mas o JS não pode parar de achar o que precisa;
  D. nome acessível nos botões de ação (ícone no desktop) e nos checkboxes;
  E. linha "pendente" (guia emitida sem lançamento PCLANC) marcada, e a nota sem
     guia não marcada;
  F. estado vazio com saída ("Limpar filtros");
  G. orçamento de largura: soma das colunas rígidas x área útil em 1440/1366/1024
     — o nome do cliente é a ÚNICA coluna elástica (foi o que impedia a tabela
     de estourar);
  H. o aviso "Integrando..." SUBSTITUI as ações — ao lado delas ele estourava a
     coluna fixa e abria rolagem horizontal na página inteira (visto em produção
     em 04/11/2026, nota 2121);
  I. cor do título de modal colorido e de `<code>` (o título saía escuro sobre o
     `bg-info` e o protocolo saía em rosa do Bootstrap).

Roda contra um SQLite temporário — NÃO escreve no banco de desenvolvimento.

Execução:
    python -m unittest tests.test_notas_ui -v
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from lxml import html as lxml_html  # noqa: E402

from config.config import Config  # noqa: E402

# Banco isolado ANTES de criar a aplicação: `create_app()` lê a URI da config.
_URI_ORIGINAL_MODULO = Config.SQLALCHEMY_DATABASE_URI
_DIR_BANCO = Path(tempfile.mkdtemp(prefix='wingnre-ui-notas-'))
_BANCO = _DIR_BANCO / 'ui.db'


def tearDownModule():
    """Devolve a URI do banco mesmo quando o ``setUpClass`` quebra.

    O ``tearDownClass`` da turma não roda se o ``setUpClass`` levantar — e a
    URI do banco de teste ficaria valendo para os módulos seguintes, que
    passariam a falhar em cascata com "unable to open database file" (visto na
    suíte completa em 23/11/2026, quando a pasta temporária estava bloqueada).
    """
    Config.SQLALCHEMY_DATABASE_URI = _URI_ORIGINAL_MODULO


TEMPLATE = (RAIZ / 'app' / 'templates' / 'notas' / 'listar.html').read_text(encoding='utf-8')
CSS_NOTAS = (RAIZ / 'app' / 'static' / 'css' / 'notas.css').read_text(encoding='utf-8')
CSS_MARCA = (RAIZ / 'app' / 'static' / 'css' / 'marca.css').read_text(encoding='utf-8')
CSS_TOKENS = (RAIZ / 'app' / 'static' / 'css' / 'tokens.css').read_text(encoding='utf-8')

COLUNAS = ['cel-check', 'cel-nota', 'cel-emissao', 'cel-cliente', 'cel-situacao',
           'cel-valores', 'cel-acoes']
CABECALHOS = ['Nota', 'Emissão', 'Cliente', 'Situação GNRE', 'Valores', 'Ações']

# Área útil da tabela, em px de CSS (ver app.css / marca.css):
#   sidebar fixa 264 + padding do conteúdo (24 de cada lado, ≥992px) + borda do card.
SIDEBAR = 264
PADDING_CONTEUDO = 2 * 24
BORDA_CARD = 2
# O nome do cliente pode truncar, mas precisa continuar mostrando algo (~10 letras).
MINIMO_CLIENTE = 96


# ------------------------------------------------------------------- helpers
def _texto(elemento) -> str:
    return ' '.join(''.join(elemento.itertext()).split())


def _apenas_letras(texto: str) -> str:
    return ' '.join(re.sub(r'[^A-Za-zÀ-ÿ ]', ' ', texto).split())


def _recortar_media(css: str, consulta: str) -> tuple[str, str]:
    """Devolve (conteúdo de TODOS os @media (consulta), css sem eles).

    `consulta` é a assinatura sem parênteses, ex.: 'max-width: 767.98px'. São
    vários blocos por consulta (a tela tem mais de um `@media (max-width:
    1199.98px)`), então o conteúdo é concatenado.
    """
    assinatura = '@media (%s)' % consulta
    achados: list[str] = []
    while True:
        inicio = css.find(assinatura)
        if inicio < 0:
            break
        abre = css.find('{', inicio)
        profundidade = 0
        fim = len(css)
        for indice in range(abre, len(css)):
            if css[indice] == '{':
                profundidade += 1
            elif css[indice] == '}':
                profundidade -= 1
                if profundidade == 0:
                    fim = indice + 1
                    break
        achados.append(css[abre + 1:fim - 1])
        css = css[:inicio] + css[fim:]
    return '\n'.join(achados), css


def _sem_comentarios_css(texto: str) -> str:
    """Comentário não pinta nada: uma cor citada na explicação não é uso."""
    return re.sub(r'/\*.*?\*/', ' ', texto, flags=re.S)


def _larguras_px(trecho: str) -> dict[str, int]:
    """Larguras fixas declaradas para as colunas da tabela de notas."""
    achados = re.findall(
        r'#tabela-notas\s+\.cel-([a-z]+)\s*\{[^}]*?width:\s*(\d+)px', trecho)
    return {'cel-' + nome: int(valor) for nome, valor in achados}


def _contraste(cor_a: str, cor_b: str) -> float:
    def _canais(cor: str) -> tuple[int, int, int]:
        valor = cor.strip().lstrip('#')
        if len(valor) == 3:
            valor = ''.join(c * 2 for c in valor)
        return int(valor[0:2], 16), int(valor[2:4], 16), int(valor[4:6], 16)

    def _luminancia(rgb: tuple[int, int, int]) -> float:
        def canal(v: float) -> float:
            v = v / 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = (canal(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    a, b = _luminancia(_canais(cor_a)), _luminancia(_canais(cor_b))
    claro, escuro = max(a, b), min(a, b)
    return (claro + 0.05) / (escuro + 0.05)


def _token(nome: str) -> str:
    achado = re.search(rf'{re.escape(nome)}:\s*([^;]+);', CSS_TOKENS)
    return achado.group(1).strip() if achado else ''


# ------------------------------------------------------------------- fixture
class ListaNotasUI(unittest.TestCase):
    """Renderiza a tela real (Flask test client) contra um banco temporário."""

    @classmethod
    def setUpClass(cls):
        cls._uri_original = Config.SQLALCHEMY_DATABASE_URI
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{_BANCO.as_posix()}'

        from app import create_app, db
        from app.models.guia_gnre import GuiaGNRE
        from app.models.nota_fiscal import NotaFiscal

        cls.app = create_app()
        cls.ctx = cls.app.app_context()
        cls.ctx.push()

        def nota(numnota, uf, valor_total, difal, fcp, chave):
            return NotaFiscal(
                codfilial='2', numtransvenda=70000 + numnota, numnota=numnota,
                data_emissao=date(2026, 10, 24), valor_total=valor_total,
                cliente=f'CLIENTE TESTE {numnota}', uf_destino=uf, status='ATIVA',
                tem_difal=True, valor_difal_total=difal, valor_fcp_total=fcp,
                chave_nfe=chave, cnpj_cliente='12345678000190',
                ie_cliente='ISENTO', tipo_pessoa_fj='J', codibge_destino='2100000',
                cgc_filial='12345678000190', municipio_destino='MUNICIPIO TESTE',
            )

        # 9501 — AL (UF com FCP separado), guia EMITIDA com código de barras e
        # recibo: exercita os 3 valores, o protocolo e as ações de impressão.
        cls.nota_emitida = nota(
            9501, 'AL', 1234.56, 98.76, 12.34, '1' * 44)
        # 9502 — MA, sem guia: só 2 valores (FCP 0) e o formulário de integração.
        cls.nota_sem_guia = nota(9502, 'MA', 24.00, 3.84, 0.0, '2' * 44)
        # 9503 — BA, guia EM PROCESSAMENTO: aciona o badge de auto-refresh.
        cls.nota_processando = nota(9503, 'BA', 210.90, 12.50, 0.0, '3' * 44)

        db.session.add_all([cls.nota_emitida, cls.nota_sem_guia, cls.nota_processando])
        db.session.flush()

        cls.guia_emitida = GuiaGNRE(
            nota_id=cls.nota_emitida.id, uf_favorecida='AL', codigo_receita='100102',
            codigo_barras='9' * 44, recibo_lote='26000000000001',
            valor_principal=98.76, valor_fecp=12.34, valor_total=111.10,
            data_vencimento=date(2026, 10, 25), status='EMITIDA',
            ambiente_integracao='producao',
        )
        cls.guia_processando = GuiaGNRE(
            nota_id=cls.nota_processando.id, uf_favorecida='BA', codigo_receita='100102',
            recibo_lote='26000000000002', valor_principal=12.50, valor_fecp=0.0,
            valor_total=12.50, data_vencimento=date(2026, 10, 25),
            status='EM_PROCESSAMENTO', ambiente_integracao='producao',
        )
        db.session.add_all([cls.guia_emitida, cls.guia_processando])
        db.session.commit()

        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sessao:
            sessao['usuario'] = {'usuariodb': 'TESTE', 'matricula': '1', 'nome': 'Teste'}

    @classmethod
    def tearDownClass(cls):
        from app import db
        db.session.remove()
        cls.ctx.pop()
        Config.SQLALCHEMY_DATABASE_URI = cls._uri_original
        shutil.rmtree(_DIR_BANCO, ignore_errors=True)

    # ---------------------------------------------------------------- apoio
    def _abrir(self, query: str = 'per_page=20'):
        resposta = self.client.get('/notas/?' + query)
        self.assertEqual(resposta.status_code, 200)
        return lxml_html.fromstring(resposta.data.decode('utf-8'))

    def _linha(self, arvore, numnota: int):
        for linha in arvore.xpath("//table[@id='tabela-notas']/tbody/tr"):
            numeros = linha.xpath(".//span[contains(@class,'nota-num')]")
            if numeros and _texto(numeros[0]) == str(numnota):
                return linha
        self.fail(f'nota {numnota} não apareceu na listagem')

    def _celula(self, linha, classe: str):
        celulas = linha.xpath(
            "./td[contains(concat(' ', normalize-space(@class), ' '), ' %s ')]" % classe)
        self.assertTrue(celulas, f'célula .{classe} não encontrada na linha')
        return celulas[0]

    def _valores(self, linha):
        """Lista de (rótulo, número) da coluna de valores, na ordem renderizada."""
        celula = self._celula(linha, 'cel-valores')
        rotulos = [_texto(el) for el in celula.xpath(".//span[contains(@class,'valor-rotulo')]")]
        numeros = [_texto(el) for el in celula.xpath(".//span[contains(@class,'valor-num')]")]
        self.assertEqual(len(rotulos), len(numeros), 'rótulo e número fora de par')
        return list(zip(rotulos, numeros))

    # ------------------------------------------------------- A. estrutura
    def test_ordem_das_colunas(self):
        arvore = self._abrir()
        classes = []
        for th in arvore.xpath("//table[@id='tabela-notas']/thead/tr/th"):
            # `sortable` é comportamento do cabeçalho; a coluna é a 1ª classe.
            classes.append((th.get('class') or '').split()[0])
        self.assertEqual(classes, COLUNAS)

    def test_cabecalhos_organizam_as_informacoes(self):
        arvore = self._abrir()
        textos = [_apenas_letras(_texto(th))
                  for th in arvore.xpath("//table[@id='tabela-notas']/thead/tr/th")]
        textos = [t for t in textos if t]  # a 1ª coluna é só o checkbox
        self.assertEqual(len(textos), len(CABECALHOS))
        for esperado, achado in zip(CABECALHOS, textos):
            self.assertTrue(achado.startswith(esperado),
                            f'cabeçalho "{achado}" não começa por "{esperado}"')

    def test_cada_linha_tem_as_sete_celulas(self):
        arvore = self._abrir()
        linhas = arvore.xpath("//table[@id='tabela-notas']/tbody/tr")
        self.assertEqual(len(linhas), 3, 'esperava as três notas do fixture')
        for linha in linhas:
            celulas = linha.xpath('./td')
            self.assertEqual(len(celulas), 7)
            for classe in COLUNAS:
                self._celula(linha, classe)  # falha se a classe sumir

    # ---------------------------------------------------- A/B. valores
    def test_valores_na_ordem_difal_fcp_valor_da_nota(self):
        linha = self._linha(self._abrir(), 9501)
        rotulos = [rotulo for rotulo, _ in self._valores(linha)]
        self.assertEqual([r.lower() for r in rotulos],
                         ['difal', 'fcp', 'valor da nota'])

    def test_valor_da_nota_sem_fcp_quando_nao_ha_fcp(self):
        # MA, FCP 0 e sem emissão separada: a linha FCP é omitida, mas a ordem
        # dos que sobram continua Difal > Valor da Nota.
        linha = self._linha(self._abrir(), 9502)
        rotulos = [rotulo for rotulo, _ in self._valores(linha)]
        self.assertEqual([r.lower() for r in rotulos], ['difal', 'valor da nota'])

    def test_moeda_formatada_em_pt_br(self):
        arvore = self._abrir()
        linha = self._linha(arvore, 9501)
        numeros = dict((r.lower(), n) for r, n in self._valores(linha))
        self.assertEqual(numeros['difal'], 'R$ 98,76')
        self.assertEqual(numeros['fcp'], 'R$ 12,34')
        self.assertEqual(numeros['valor da nota'], 'R$ 1.234,56')
        corpo = lxml_html.tostring(arvore, encoding='unicode')
        self.assertNotIn('R$ 1234.56', corpo, 'moeda em formato americano')
        self.assertIsNone(re.search(r'R\$\s\d+\.\d{2}(?!\d)', corpo),
                          'número com ponto decimal (formato americano)')

    # ------------------------------------------------------- C. ganchos JS
    def test_ganchos_do_js_continuam_na_pagina(self):
        arvore = self._abrir()
        for identificador in (
            'check-todas', 'count-selecionadas', 'count-print-selecionadas',
            'count-lancavel', 'btn-imprimir-guias', 'btn-integrar-selecionadas',
            'btn-lancar-pclanc-lote', 'btn-marcar-imprimir', 'btn-marcar-integrar',
            'btn-limpar-selecao', 'campo-busca', 'gnre-autorefresh-badge',
        ):
            self.assertTrue(arvore.xpath(f"//*[@id='{identificador}']"),
                            f'falta o gancho #{identificador}')
        self.assertTrue(arvore.xpath("//input[contains(@class,'nota-checkbox')]"))
        # A linha sem guia tem o formulário de integração (handler de submit).
        linha = self._linha(arvore, 9502)
        self.assertTrue(linha.xpath(".//form[contains(@class,'integrar-form')]"))
        # `marcarLinhaIntegrando` procura exatamente este data-label.
        self.assertTrue(linha.xpath("./td[@data-label='Ações']"))

    def test_auto_refresh_aparece_com_guia_em_processamento(self):
        arvore = self._abrir()
        badge = arvore.xpath("//*[@id='gnre-autorefresh-badge']")
        self.assertTrue(badge, 'guia EM_PROCESSAMENTO deveria ligar o auto-refresh')
        self.assertIn('Atualizando', _texto(badge[0]))

    # --------------------------------------------------- D. acessibilidade
    def test_botoes_de_acao_tem_nome_acessivel(self):
        arvore = self._abrir()
        botoes = arvore.xpath(
            "//td[@data-label='Ações']//*[self::a or self::button]"
            "[contains(@class,'btn-icone')]")
        self.assertTrue(botoes, 'nenhum botão de ação encontrado')
        for botao in botoes:
            self.assertTrue(botao.xpath(".//span[contains(@class,'acao-texto')]"),
                            'botão de ação sem texto para leitor de tela')

    def test_checkboxes_tem_rotulo(self):
        arvore = self._abrir()
        for caixa in arvore.xpath("//input[@type='checkbox']"):
            self.assertTrue((caixa.get('aria-label') or '').strip(),
                            f"checkbox {caixa.get('id') or caixa.get('value')} sem aria-label")

    # ------------------------------------------- E. destaque da pendência
    def test_linha_pendente_so_com_guia_sem_lancamento(self):
        arvore = self._abrir()
        com_guia = self._linha(arvore, 9501)
        self.assertIn('linha-pendente', (com_guia.get('class') or ''),
                      'guia emitida sem lançamento PCLANC deveria acentuar a linha')
        sem_guia = self._linha(arvore, 9502)
        self.assertNotIn('linha-pendente', (sem_guia.get('class') or ''),
                         'nota sem guia não é "pendente de imprimir/lançar"')

    # ------------------------------------------------------- F. vazio
    def test_estado_vazio_tem_saida(self):
        arvore = self._abrir('busca=ZZZZNAOEXISTE')
        texto = _texto(arvore)
        self.assertIn('Nenhuma nota fiscal encontrada', texto)
        self.assertTrue(arvore.xpath("//a[contains(@href,'/notas/')][contains(.,'Limpar filtros')]"),
                        'estado vazio sem ação para limpar os filtros')

    # ------------------------------------ G. orçamento de largura (medido)
    def test_orcamento_de_largura_nao_estoura(self):
        _, sem_card = _recortar_media(CSS_NOTAS, 'max-width: 767.98px')
        bloco_1199, _ = _recortar_media(CSS_NOTAS, 'max-width: 1199.98px')
        base = _recortar_media(sem_card, 'max-width: 1199.98px')[1]
        larguras_base = _larguras_px(base)
        larguras_1199 = _larguras_px(bloco_1199)
        self.assertTrue(larguras_base and larguras_1199)

        # No desktop o cliente é a ÚNICA coluna elástica — é o que faz a conta
        # abaixo valer (as demais têm largura fixa).
        elasticas = set(re.findall(
            r'#tabela-notas\s+\.cel-([a-z]+)\s*\{[^}]*?width:\s*auto', base))
        self.assertEqual(elasticas, {'cliente'})

        casos = [
            (1440, larguras_base, True),
            (1366, larguras_base, True),
            (1024, larguras_1199, False),  # ≤1199 a coluna Emissão some
        ]
        for viewport, larguras, com_emissao in casos:
            util = viewport - SIDEBAR - PADDING_CONTEUDO - BORDA_CARD
            colunas = [c for c in COLUNAS if c not in ('cel-check', 'cel-cliente')]
            if not com_emissao:
                colunas.remove('cel-emissao')
            rigido = larguras['cel-check'] + sum(larguras[c] for c in colunas)
            self.assertGreaterEqual(
                util - rigido, MINIMO_CLIENTE,
                f'em {viewport}px sobra só {util - rigido}px para o cliente '
                f'(mínimo {MINIMO_CLIENTE}) — a tabela estoura')

    def test_coluna_de_acoes_cabe_as_cinco_acoes(self):
        # Pior caso: guia em ERRO (ver erro, reconsultar, reenviar, cancelar, XML).
        _, sem_card = _recortar_media(CSS_NOTAS, 'max-width: 767.98px')
        base = _recortar_media(sem_card, 'max-width: 1199.98px')[1]
        larguras = _larguras_px(base)
        minimo_botao = int(re.search(
            r'\.btn-icone\s*\{[^}]*?min-width:\s*(\d+)px', CSS_NOTAS).group(1))
        espaco = int(re.search(
            r'\.acoes-grupo\s*\{[^}]*?gap:\s*(\d+)px', CSS_NOTAS).group(1))
        padding = 2 * 12  # var(--space-3) nas laterais da célula (desktop)
        necessario = 5 * minimo_botao + 4 * espaco + padding
        self.assertLessEqual(
            necessario, larguras['cel-acoes'],
            f'5 ações pedem {necessario}px numa coluna de {larguras["cel-acoes"]}px '
            '— a linha em erro voltaria a estourar')

    # ------------------------------- H. aviso "Integrando" no lugar das ações
    def test_aviso_integrando_substitui_as_acoes(self):
        self.assertIn(".acoes-grupo').hide()", TEMPLATE,
                      'o aviso precisa ESCONDER o grupo de ações')
        self.assertIn('aviso-integrando', TEMPLATE)
        self.assertNotIn("$acao.prepend(", TEMPLATE,
                         'badge ao lado do grupo estourava a coluna fixa')
        self.assertNotIn('style="font-size:0.7rem"', TEMPLATE,
                         'estilo inline no template (design.md §0.4)')
        self.assertIn('.aviso-integrando', CSS_NOTAS)

    # ----------------------------------- I. cor do título do modal e de <code>
    def test_titulo_de_modal_colorido_herda_a_cor_do_cabecalho(self):
        self.assertIn('.modal-header.text-white .modal-title { color: #fff; }', CSS_MARCA)
        # Os dois modais da tela (recibo e erro) são cabeçalhos sólidos.
        cabecalhos = re.findall(r'class="modal-header ([^"]+)"', TEMPLATE)
        self.assertGreaterEqual(len(cabecalhos), 2)
        for classes in cabecalhos:
            self.assertIn('text-white', classes,
                          'cabeçalho colorido sem text-white: o título volta a sumir')
        razao = _contraste('#ffffff', _token('--brand-700'))
        self.assertGreaterEqual(razao, 4.5,
                                f'branco sobre --brand-700 mede {razao:.2f}:1')

    def test_protocolo_usa_a_cor_da_marca_e_nao_o_rosa_do_bootstrap(self):
        self.assertIn('code { color: var(--brand-800); }', CSS_MARCA)
        # O comentário da regra cita o rosa antigo para explicar o defeito —
        # cor citada na explicação não é uso (mesma armadilha do verificar_design).
        self.assertNotIn('#e83e8c', _sem_comentarios_css(CSS_MARCA + CSS_NOTAS))


class EstiloDaLista(unittest.TestCase):
    """O CSS da tela saiu do template e virou arquivo próprio (design.md §0.4)."""

    def test_template_aponta_para_o_css_da_tela(self):
        self.assertIn("css/notas.css", TEMPLATE)
        self.assertNotIn('#tabela-notas .form-check-input', TEMPLATE,
                         'CSS da tabela voltou para dentro do template')
        self.assertIsNone(re.search(r'<style>\s*#tabela-notas', TEMPLATE))

    def test_layout_fixo_e_cabecalho_sticky(self):
        self.assertIn('table-layout: fixed', CSS_NOTAS)
        bloco_1200, sem_1200 = _recortar_media(CSS_NOTAS, 'min-width: 1200px')
        self.assertIn('position: sticky', bloco_1200)
        self.assertNotIn('position: sticky', sem_1200,
                         'sticky fora do @media trava a primeira linha quando há '
                         'container de rolagem')

    def test_card_no_celular(self):
        bloco, _ = _recortar_media(CSS_NOTAS, 'max-width: 767.98px')
        self.assertTrue(bloco, 'não existe o ponto de quebra do card')
        self.assertIn('grid-template-areas', bloco)
        self.assertIn('cel-valores', bloco)
        self.assertIn('--alvo-minimo', bloco, 'alvo de toque de 44px no card')

    def test_emissao_some_antes_do_card(self):
        bloco, _ = _recortar_media(CSS_NOTAS, 'max-width: 1199.98px')
        self.assertRegex(bloco, r'\.cel-emissao\s*\{\s*display:\s*none')

    def test_movimento_reduzido_e_respeitado(self):
        self.assertIn('prefers-reduced-motion', CSS_NOTAS)
