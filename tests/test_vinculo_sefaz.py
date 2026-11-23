"""Contrato do vínculo fornecedor × CNPJ da SEFAZ (tela de cadastro das UFs).

Pedido do usuário (23/11/2026): *"Crie um script executável na tela de cadastro
para vincular o CNPJ da SEFAZ de cada UF e ao cadastro de fornecedor no
Oracle/Winthor. Hoje preciso cadastrar no Oracle e vincular manualmente na
tela. Em caso de divergência, deve prevalecer o cadastro do usuário, mas com
alerta (badge amarela) de divergência e informar o CNPJ 'correto'. Em caso de
ausência de cadastro no Winthor, orientar o usuário o CNPJ faltante para
cadastrar."*

O que está medido aqui (e não só descrito):

  A. as regras do serviço: OK / DIVERGENTE / VINCULADO / AUSENTE / AMBIGUO /
     INVALIDO / SEM_CNPJ — em especial **divergência NÃO sobrescreve** o
     ``codfornec`` da tela (o cadastro do usuário prevalece);
  B. o único caso que grava vínculo é o código atual inexistente/excluído no
     ERP — e o seed (config.toml) na subida NÃO desfaz esse vínculo;
  C. a ausência no ERP devolve o CNPJ que falta cadastrar (no resultado e na
     tela), e o ERP fora do ar é erro de conexão — nunca "não cadastrado";
  D. o contrato da tela: botão que executa a conferência, badge amarela na
     divergência com o CNPJ correto, badge vermelha na ausência com o CNPJ a
     cadastrar, e o campo "CNPJ da SEFAZ" no formulário;
  E. nada é escrito no Oracle: as duas queries do registry são LEITURA.

Roda contra SQLite temporário e Oracle FALSO — não toca em banco de
desenvolvimento nem no ERP.

Execução:
    python -m unittest tests.test_vinculo_sefaz -v
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from lxml import html as lxml_html  # noqa: E402

from config.config import Config  # noqa: E402

# Banco isolado ANTES de criar a aplicação (create_app lê a URI da config).
# Fica em data/ (ignorado pelo git) e não no temp do sistema: é a convenção
# dos testes/diagnósticos deste projeto (data/.teste-*.db) e funciona também
# onde a pasta temporária do Windows é bloqueada para a aplicação.
_DIR_BANCO = RAIZ / 'data'
_BANCO = _DIR_BANCO / '.teste-vinculo-sefaz.db'
_URI_ORIGINAL = Config.SQLALCHEMY_DATABASE_URI
for _arquivo in (_BANCO, Path(f'{_BANCO}-wal'), Path(f'{_BANCO}-shm')):
    _arquivo.unlink(missing_ok=True)
Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{_BANCO.as_posix()}'

from app import create_app, db  # noqa: E402
from app.models.configuracao import ConfiguracaoSistema, FornecedorUF  # noqa: E402
from app.services import vinculo_sefaz  # noqa: E402
from app.services.query_registry import QUERIES  # noqa: E402

_APP = None


def _app():
    """Cria a aplicação uma única vez (seed + migração de schema incluídos).

    A URI é fixada aqui, imediatamente antes do ``create_app()``: outros módulos
    de teste mexem em ``Config.SQLALCHEMY_DATABASE_URI`` e a ordem de execução
    da suíte não pode decidir se este teste aponta para o banco de
    desenvolvimento (ver o mesmo cuidado em ``tests/test_notas_ui.py``).
    """
    global _APP
    if _APP is None:
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{_BANCO.as_posix()}'
        _APP = create_app()
        _APP.config['WTF_CSRF_ENABLED'] = False
    return _APP


# ---------------------------------------------------------------------------
# Dublês do ERP (nada de Oracle nos testes)
# ---------------------------------------------------------------------------
def _fornecedor(codfornec, cgc, excluido=False, nome=None):
    return {
        'codfornec': codfornec,
        'fornecedor': nome or f'FORNECEDOR {codfornec}',
        'cgc': ''.join(c for c in str(cgc) if c.isdigit()),
        'excluido': excluido,
        'data_exclusao': '01/01/2026' if excluido else None,
    }


class ConsultaFalsa:
    """``ConsultaWinthorFornecedor`` de mentira: responde de dicionários."""

    def __init__(self, por_cnpj=None, por_codigo=None):
        self.por_cnpj_map = por_cnpj or {}
        self.por_codigo_map = por_codigo or {}
        self.aberta = False

    def abrir(self):
        self.aberta = True
        return self

    def fechar(self):
        self.aberta = False

    def por_cnpj(self, cnpj):
        return list(self.por_cnpj_map.get(vinculo_sefaz.limpar_cnpj(cnpj), []))

    def por_codfornec(self, codfornec):
        if codfornec is None:
            return None
        return self.por_codigo_map.get(int(codfornec))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.fechar()


class ConsultaSemConexao(ConsultaFalsa):
    """ERP fora do ar: a conferência tem de dizer ISSO, não "não cadastrado"."""

    def abrir(self):
        raise vinculo_sefaz.ErroConsultaWinthor('sem conexão com o Winthor')


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------
class _BaseVinculo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        cls.ctx = cls.app.app_context()
        cls.ctx.push()

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        cls.ctx.pop()

    def setUp(self):
        FornecedorUF.query.delete()
        # A impressão do catálogo gravada pelo create_app (seed) é removida:
        # cada teste começa como uma "primeira subida".
        ConfiguracaoSistema.query.filter_by(
            chave=vinculo_sefaz.CHAVE_IMPRESSAO_CATALOGO).delete()
        db.session.commit()

    # ---------------------------------------------------------------- helpers
    def _uf(self, uf, codfornec, cnpj_sefaz=None):
        registro = FornecedorUF(
            uf=uf, codfornec=codfornec, fornecedor=f'SEFAZ {uf}',
            codconta='100018', historico_padrao=f'DIFAL - {uf}',
            cnpj_sefaz=cnpj_sefaz,
        )
        db.session.add(registro)
        db.session.commit()
        return registro

    def _conferir(self, consulta, fornecedores=None, aplicar=True):
        return vinculo_sefaz.conferir(
            fornecedores=fornecedores or FornecedorUF.query.all(),
            consulta=consulta,
            aplicar=aplicar,
        )


# ---------------------------------------------------------------------------
# A/B/C — regras do serviço
# ---------------------------------------------------------------------------
class TestRegrasDeVinculo(_BaseVinculo):
    MG = '16907746000113'
    PA = '05054903000179'
    MA = '03526252000147'
    SP = '46377222000129'

    def test_cnpj_helpers(self):
        self.assertTrue(vinculo_sefaz.cnpj_valido('16.907.746/0001-13'))
        self.assertFalse(vinculo_sefaz.cnpj_valido('16.907.746/0001-14'))
        self.assertFalse(vinculo_sefaz.cnpj_valido('11111111111111'))
        self.assertFalse(vinculo_sefaz.cnpj_valido(''))
        self.assertEqual(
            vinculo_sefaz.formatar_cnpj('16907746000113'), '16.907.746/0001-13')
        # O CGC do Winthor vem com máscara: comparar por dígitos, sempre.
        self.assertEqual(
            vinculo_sefaz.limpar_cnpj('16.907.746/0001-13'), '16907746000113')

    def test_ok_quando_o_vinculo_tem_o_cnpj_da_sefaz(self):
        self._uf('MG', 7346, self.MG)
        consulta = ConsultaFalsa(
            {self.MG: [_fornecedor(7346, '16.907.746/0001-13')]},
            {7346: _fornecedor(7346, '16.907.746/0001-13')},
        )
        resumo = self._conferir(consulta)
        resultado = resumo.resultados[0]
        self.assertEqual(resultado.situacao, vinculo_sefaz.OK)
        self.assertFalse(resultado.vinculou)

    def test_divergencia_prevalece_o_cadastro_do_usuario(self):
        # PA da tela aponta para o fornecedor 800492; o CNPJ da SEFAZ da PA
        # está no 800643. NADA pode ser sobrescrito — e o CNPJ correto tem
        # de aparecer no resultado e na mensagem.
        registro = self._uf('PA', 800492, self.PA)
        consulta = ConsultaFalsa(
            {self.PA: [_fornecedor(800643, '05.054.903/0001-79')]},
            {800492: _fornecedor(800492, '25.043.514/0001-55')},
        )
        resultado = self._conferir(consulta).resultados[0]

        self.assertEqual(resultado.situacao, vinculo_sefaz.DIVERGENTE)
        self.assertEqual(resultado.cor, 'warning', 'divergência é badge AMARELA')
        self.assertFalse(resultado.vinculou)
        self.assertEqual(registro.codfornec, 800492, 'cadastro da tela prevalece')
        self.assertEqual(registro.cnpj_situacao, vinculo_sefaz.DIVERGENTE)
        self.assertEqual(registro.cnpj_vinculado, '25043514000155')
        self.assertIn('05.054.903/0001-79', resultado.mensagem)
        self.assertIn('800643', resultado.mensagem)
        self.assertIn('Cadastro da tela mantido', resultado.mensagem)
        # O achado único no ERP fica gravado para o botão "Usar este".
        self.assertEqual(registro.cnpj_codfornec_winthor, 800643)
        self.assertTrue(registro.pode_usar_fornecedor_winthor())

    def test_ausente_orienta_o_cnpj_faltante(self):
        registro = self._uf('MA', 800481, self.MA)
        consulta = ConsultaFalsa(
            {}, {800481: _fornecedor(800481, '07.467.623/0001-18')})
        resumo = self._conferir(consulta)

        resultado = resumo.resultados[0]
        self.assertEqual(resultado.situacao, vinculo_sefaz.AUSENTE)
        self.assertEqual(resultado.cor, 'danger')
        self.assertTrue(resultado.falta_cadastrar)
        self.assertEqual(
            [r.uf for r in resumo.faltantes], ['MA'],
            'o CNPJ que falta cadastrar tem de estar na lista de faltantes')
        self.assertIn('03.526.252/0001-47', resultado.mensagem)
        self.assertIn('07.467.623/0001-18', resultado.mensagem,
                      'mostra também o CNPJ do vínculo atual, para o usuário decidir')
        self.assertEqual(registro.codfornec, 800481, 'vínculo não é alterado')
        self.assertEqual(registro.cnpj_situacao, vinculo_sefaz.AUSENTE)

    def test_vincula_quando_o_codigo_da_tela_nao_existe_no_erp(self):
        registro = self._uf('SP', 999999, self.SP)
        consulta = ConsultaFalsa(
            {self.SP: [_fornecedor(800295, '46.377.222/0001-29',
                                    nome='SECRETARIA DA FAZENDA E PLANEJAMENTO')]},
            {},
        )
        resultado = self._conferir(consulta).resultados[0]

        self.assertEqual(resultado.situacao, vinculo_sefaz.VINCULADO)
        self.assertTrue(resultado.vinculou)
        self.assertEqual(registro.codfornec, 800295)
        self.assertEqual(registro.fornecedor, 'SECRETARIA DA FAZENDA E PLANEJAMENTO')
        self.assertEqual(registro.cnpj_vinculado, '46377222000129')
        self.assertIsNotNone(registro.cnpj_verificado_em)

    def test_vincula_quando_o_codigo_da_tela_foi_excluido_no_erp(self):
        self._uf('ES', 15515, '27080571000130')
        consulta = ConsultaFalsa(
            {'27080571000130': [_fornecedor(800479, '27.080.571/0001-30')]},
            {15515: _fornecedor(15515, '27.080.571/0001-30', excluido=True)},
        )
        resultado = self._conferir(consulta).resultados[0]
        self.assertEqual(resultado.situacao, vinculo_sefaz.VINCULADO)
        self.assertIn('excluído', resultado.mensagem)
        self.assertEqual(FornecedorUF.query.first().codfornec, 800479)

    def test_cnpj_em_varios_cadastros_nao_adivinha(self):
        # Vínculo atual inexistente no ERP + CNPJ da SEFAZ em 2 cadastros:
        # escolher um deles seria adivinhar.
        registro = self._uf('RJ', 999999, '42498675000152')
        consulta = ConsultaFalsa(
            {'42498675000152': [
                _fornecedor(9914, '42.498.675/0001-52'),
                _fornecedor(800297, '42.498.675/0001-52'),
            ]},
            {},
        )
        resultado = self._conferir(consulta).resultados[0]

        self.assertEqual(resultado.situacao, vinculo_sefaz.AMBIGUO)
        self.assertFalse(resultado.vinculou)
        self.assertIn('800297', resultado.mensagem)
        self.assertEqual(registro.codfornec, 999999, 'não escolhe sozinho')

    def test_varios_cadastros_com_o_mesmo_cnpj_mas_vinculo_valido_continua_ok(self):
        # Caso real do RJ: 9914 e 800297 têm o MESMO CNPJ. O vínculo aponta
        # para um deles — é OK, não é divergência nem ambiguidade.
        self._uf('RJ', 800297, '42498675000152')
        consulta = ConsultaFalsa(
            {'42498675000152': [
                _fornecedor(9914, '42.498.675/0001-52'),
                _fornecedor(800297, '42.498.675/0001-52'),
            ]},
            {800297: _fornecedor(800297, '42.498.675/0001-52')},
        )
        resultado = self._conferir(consulta).resultados[0]
        self.assertEqual(resultado.situacao, vinculo_sefaz.OK)

    def test_cnpj_invalido_nao_consulta_o_erp(self):
        self._uf('SP', 800480, '46377222000128')  # DV errado
        consulta = ConsultaFalsa()
        resultado = self._conferir(consulta).resultados[0]
        self.assertEqual(resultado.situacao, vinculo_sefaz.INVALIDO)
        self.assertIn('dígito verificador', resultado.mensagem)

    def test_uf_sem_cnpj_da_sefaz(self):
        self._uf('AC', 800494, None)
        resultado = self._conferir(ConsultaFalsa()).resultados[0]
        self.assertEqual(resultado.situacao, vinculo_sefaz.SEM_CNPJ)
        self.assertIn('informe o cnpj', resultado.mensagem.lower())

    def test_conferencia_a_seco_nao_grava_nada(self):
        registro = self._uf('SP', 999999, self.SP)
        consulta = ConsultaFalsa(
            {self.SP: [_fornecedor(800295, '46.377.222/0001-29')]}, {})
        resultado = self._conferir(consulta, aplicar=False).resultados[0]

        self.assertEqual(resultado.situacao, vinculo_sefaz.VINCULAVEL)
        self.assertFalse(resultado.vinculou)
        self.assertEqual(registro.codfornec, 999999, 'a seco não grava vínculo')
        self.assertIsNone(registro.cnpj_situacao, 'a seco não grava resultado')

    def test_erp_fora_do_ar_e_erro_de_conexao(self):
        self._uf('MG', 7346, self.MG)
        with mock.patch.object(vinculo_sefaz, 'ConsultaWinthorFornecedor',
                               lambda: ConsultaSemConexao()):
            with self.assertRaises(vinculo_sefaz.ErroConsultaWinthor):
                self._conferir(None)

    def test_seed_do_config_toml_nao_desfaz_o_vinculo_da_tela(self):
        """O vínculo feito pelo CNPJ tem de sobreviver ao restart da aplicação.

        Era o risco real da feature: ``inicializar_dados_padrao`` reaplicava o
        ``config.toml`` a cada subida e devolveria o código antigo.
        """
        from app.services.seed_service import inicializar_dados_padrao

        registro = self._uf('SP', 999999, self.SP)
        consulta = ConsultaFalsa(
            {self.SP: [_fornecedor(800295, '46.377.222/0001-29')]}, {})
        self._conferir(consulta)

        inicializar_dados_padrao(verbose=False)

        atualizado = FornecedorUF.query.filter_by(uf='SP').first()
        self.assertEqual(atualizado.codfornec, 800295)
        self.assertEqual(atualizado.cnpj_situacao, vinculo_sefaz.VINCULADO)

    # ------------------------------------------------ catalogar / "Usar este"
    def test_catalogo_e_a_fonte_dos_cnpjs_da_sefaz(self):
        catalogo = vinculo_sefaz.catalogo_cnpjs()
        self.assertEqual(catalogo['MG'], self.MG)
        # MA/MT corrigidos pelo usuário em 23/11/2026 (CNPJ do Winthor)
        self.assertEqual(catalogo['MA'], '07467623000118')
        self.assertEqual(catalogo['MT'], '03507415000578')
        for uf, cnpj in catalogo.items():
            self.assertEqual(len(cnpj), 14, f'{uf}: CNPJ do catálogo sem 14 dígitos')

    def test_aplicar_catalogo_preenche_so_quem_esta_vazio(self):
        self._uf('MA', 800481, '03526252000147')  # valor antigo (errado)
        self._uf('GO', 800497, None)              # sem CNPJ
        alteracoes = vinculo_sefaz.aplicar_catalogo_cnpjs()

        self.assertEqual([uf for uf, _, _ in alteracoes], ['GO'])
        self.assertEqual(
            FornecedorUF.query.filter_by(uf='MA').first().cnpj_sefaz,
            '03526252000147', 'sem --forcar, o valor da tela não é apagado')
        self.assertEqual(
            FornecedorUF.query.filter_by(uf='GO').first().cnpj_sefaz,
            '01409655000180')

    def test_aplicar_catalogo_forcado_corrige_o_valor_gravado(self):
        registro = self._uf('MA', 800481, '03526252000147')
        registro.cnpj_situacao = vinculo_sefaz.OK
        registro.cnpj_vinculado = '03526252000147'
        db.session.commit()

        alteracoes = vinculo_sefaz.aplicar_catalogo_cnpjs(forcar=True)

        self.assertIn(
            ('MA', '03526252000147', '07467623000118'), alteracoes)
        corrigido = FornecedorUF.query.filter_by(uf='MA').first()
        self.assertEqual(corrigido.cnpj_sefaz, '07467623000118')
        self.assertIsNone(corrigido.cnpj_situacao,
                          'CNPJ novo invalida a conferência anterior')

    def test_startup_realinha_quando_o_catalogo_mudou(self):
        """A correção do catálogo tem de CHEGAR às linhas já gravadas.

        Foi o defeito real do primeiro deploy: a lista de MA/MT foi corrigida
        no código, mas as linhas do banco (com os CNPJs antigos) continuaram
        erradas e a tela seguia pedindo para "cadastrar no Winthor" um CNPJ
        que já existia no ERP.
        """
        self._uf('MA', 800481, '03526252000147')  # valor antigo (errado)

        # Primeira subida depois da correção: catálogo "novo", sem impressão
        # gravada → aplica com força.
        alteracoes = vinculo_sefaz.sincronizar_catalogo_no_startup()
        self.assertIn(('MA', '03526252000147', '07467623000118'), alteracoes)
        self.assertEqual(
            FornecedorUF.query.filter_by(uf='MA').first().cnpj_sefaz,
            '07467623000118')
        self.assertIsNotNone(
            ConfiguracaoSistema.get_valor(vinculo_sefaz.CHAVE_IMPRESSAO_CATALOGO),
            'a impressão do catálogo tem de ficar gravada')

        # Segunda subida com o MESMO catálogo: o ajuste feito na tela vale.
        registro = FornecedorUF.query.filter_by(uf='MA').first()
        registro.cnpj_sefaz = '11111111000191'
        db.session.commit()
        alteracoes = vinculo_sefaz.sincronizar_catalogo_no_startup()
        self.assertEqual(alteracoes, [])
        self.assertEqual(registro.cnpj_sefaz, '11111111000191')

    def test_startup_realinha_de_novo_quando_o_catalogo_muda_outra_vez(self):
        self._uf('MA', 800481, '03526252000147')
        vinculo_sefaz.sincronizar_catalogo_no_startup()  # grava a impressão

        registro = FornecedorUF.query.filter_by(uf='MA').first()
        registro.cnpj_sefaz = '11111111000191'  # ajuste na tela
        db.session.commit()

        # O código muda de novo (impressão diferente) → catálogo volta a mandar.
        with mock.patch.object(
            vinculo_sefaz, 'catalogo_cnpjs',
            lambda: {'MA': '07467623000118'},
        ):
            alteracoes = vinculo_sefaz.sincronizar_catalogo_no_startup()

        self.assertIn(('MA', '11111111000191', '07467623000118'), alteracoes)

    def test_marcar_catalogo_aplicado_evita_reaplicar_no_startup(self):
        self._uf('MA', 800481, '03526252000147')
        vinculo_sefaz.aplicar_catalogo_cnpjs(forcar=True)
        vinculo_sefaz.marcar_catalogo_aplicado()

        registro = FornecedorUF.query.filter_by(uf='MA').first()
        registro.cnpj_sefaz = '11111111000191'
        db.session.commit()

        self.assertEqual(vinculo_sefaz.sincronizar_catalogo_no_startup(), [])
        self.assertEqual(registro.cnpj_sefaz, '11111111000191')

    def test_usar_este_vincula_o_codigo_do_winthor(self):
        registro = self._uf('PA', 800492, self.PA)
        fornecedor_winthor = _fornecedor(
            800643, '05.054.903/0001-79', nome='SEFAZ PA')
        consulta = ConsultaFalsa(
            {self.PA: [fornecedor_winthor]},
            {800492: _fornecedor(800492, '25.043.514/0001-55'),
             800643: fornecedor_winthor},
        )

        resultado = vinculo_sefaz.aplicar_fornecedor_do_cnpj(registro, consulta=consulta)

        self.assertTrue(resultado.vinculou)
        self.assertEqual(registro.codfornec, 800643)
        self.assertEqual(registro.fornecedor, 'SEFAZ PA')
        self.assertEqual(registro.cnpj_situacao, vinculo_sefaz.OK,
                         'depois de usar, a UF está conferida')
        self.assertEqual(registro.cnpj_vinculado, '05054903000179')
        self.assertIn('Vínculo aplicado', resultado.mensagem)
        self.assertIn('800643', resultado.mensagem)
        self.assertIn('800492', resultado.mensagem, 'diz de onde saiu')

    def test_usar_este_nao_adivinha_quando_o_cnpj_esta_em_varios(self):
        registro = self._uf('RJ', 800297, '42498675000152')
        consulta = ConsultaFalsa({
            '42498675000152': [
                _fornecedor(9914, '42.498.675/0001-52'),
                _fornecedor(800297, '42.498.675/0001-52'),
            ],
        })

        resultado = vinculo_sefaz.aplicar_fornecedor_do_cnpj(registro, consulta=consulta)

        self.assertFalse(resultado.vinculou)
        self.assertEqual(resultado.situacao, vinculo_sefaz.AMBIGUO)
        self.assertEqual(registro.codfornec, 800297, 'não muda nada')
        self.assertIn('9914', resultado.mensagem)

    def test_usar_este_sem_fornecedor_no_erp(self):
        registro = self._uf('MA', 800481, self.MA)
        resultado = vinculo_sefaz.aplicar_fornecedor_do_cnpj(
            registro, consulta=ConsultaFalsa({}))

        self.assertFalse(resultado.vinculou)
        self.assertEqual(resultado.situacao, vinculo_sefaz.AUSENTE)
        self.assertEqual(registro.codfornec, 800481)
        self.assertIn('não há o que vincular', resultado.mensagem)


# ---------------------------------------------------------------------------
# D/E — a tela e o formulário
# ---------------------------------------------------------------------------
class TestTelaCadastroFornecedores(_BaseVinculo):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sessao:
            sessao['usuario'] = {'usuariodb': 'TESTE', 'matricula': '1', 'nome': 'Teste'}

    def setUp(self):
        super().setUp()
        # Cenário fixo: um OK, um DIVERGENTE (PA) e um AUSENTE (MA).
        self.mg = FornecedorUF(
            uf='MG', codfornec=7346, fornecedor='SEFAZ MG',
            codconta='100018', cnpj_sefaz='16907746000113',
            cnpj_vinculado='16907746000113', cnpj_situacao='OK',
        )
        self.pa = FornecedorUF(
            uf='PA', codfornec=800492, fornecedor='SEFAZ PA (TO!)',
            codconta='100018', cnpj_sefaz='05054903000179',
            cnpj_vinculado='25043514000155', cnpj_situacao='DIVERGENTE',
            # Achado único no ERP pelo CNPJ da SEFAZ: é o alvo do "Usar este".
            cnpj_codfornec_winthor=800643,
            cnpj_fornecedor_winthor='SEFAZ PA - SECRETARIA DA FAZENDA DO PARA',
        )
        self.ma = FornecedorUF(
            uf='MA', codfornec=800481, fornecedor='SEFAZ MA',
            codconta='100018', cnpj_sefaz='03526252000147',
            cnpj_vinculado='07467623000118', cnpj_situacao='AUSENTE',
        )
        db.session.add_all([self.mg, self.pa, self.ma])
        db.session.commit()

    # ---------------------------------------------------------------- helpers
    def _html(self, resposta):
        return lxml_html.fromstring(resposta.data.decode('utf-8'))

    def _texto(self, elemento):
        return ' '.join(''.join(elemento.itertext()).split())

    # ------------------------------------------------------------------ testes
    def test_tela_tem_o_botao_que_executa_a_conferencia(self):
        pagina = self._html(self.client.get('/configuracao/fornecedores'))

        botao = pagina.xpath("//*[@id='btn-conferir-cnpj-sefaz']")
        self.assertEqual(len(botao), 1, 'a tela de cadastro precisa do botão')
        self.assertIn('Conferir e vincular CNPJs', self._texto(botao[0]))
        formulario = botao[0].getparent()
        self.assertIsNotNone(formulario)
        self.assertEqual(formulario.get('method').upper(), 'POST',
                         'conferência grava no SQLite: tem de ser POST')
        self.assertIn('/fornecedores/conferir-cnpj', formulario.get('action'))
        # CSRF obrigatório (o app valida em todos os POST)
        self.assertEqual(len(formulario.xpath(".//input[@name='csrf_token']")), 1)

    def test_badge_amarela_de_divergencia_mostra_o_cnpj_correto(self):
        pagina = self._html(self.client.get('/configuracao/fornecedores'))
        linha = pagina.xpath("//tr[@data-uf='PA']")[0]

        self.assertEqual(linha.get('data-situacao'), 'DIVERGENTE')
        selo = linha.xpath(".//*[contains(@class,'badge-warning')]")
        self.assertTrue(selo, 'divergência tem de usar badge amarela (warning)')
        self.assertIn('Divergente', self._texto(selo[0]))
        self.assertIn('CNPJ correto: 05.054.903/0001-79', self._texto(linha))
        # Dois lados da divergência visíveis: tela e ERP.
        self.assertIn('25.043.514/0001-55', self._texto(linha))
        self.assertEqual(self.pa.codfornec, 800492, 'tela não foi alterada')

    def test_divergencia_oferece_o_codigo_do_winthor_e_o_usar_este(self):
        pagina = self._html(self.client.get('/configuracao/fornecedores'))
        linha = pagina.xpath("//tr[@data-uf='PA']")[0]
        texto = self._texto(linha)

        self.assertIn('Winthor: 800643', texto,
                      'a tela tem de mostrar o código que existe no ERP')
        self.assertIn('SEFAZ PA - SECRETARIA DA FAZENDA DO PARA', texto)

        botao = linha.xpath(".//button[contains(@class,'btn-usar-cnpj')]")
        self.assertEqual(len(botao), 1, 'falta o botão "Usar este"')
        self.assertIn('Usar este', self._texto(botao[0]))
        formulario = botao[0].getparent()
        self.assertEqual(formulario.get('method').upper(), 'POST')
        self.assertIn(f'/fornecedores/{self.pa.id}/usar-fornecedor-cnpj',
                      formulario.get('action'))
        self.assertEqual(len(formulario.xpath(".//input[@name='csrf_token']")), 1)

        # Onde não há o que usar (MG já está OK), o botão não aparece.
        self.assertFalse(
            pagina.xpath("//tr[@data-uf='MG']//button[contains(@class,'btn-usar-cnpj')]"))

    def test_usar_este_vincula_e_o_badge_vira_ok(self):
        fornecedor_winthor = _fornecedor(
            800643, '05.054.903/0001-79', nome='SEFAZ PA')
        consulta = ConsultaFalsa(
            {'05054903000179': [fornecedor_winthor]},
            {800492: _fornecedor(800492, '25.043.514/0001-55'),
             800643: fornecedor_winthor},
        )
        with mock.patch.object(vinculo_sefaz, 'ConsultaWinthorFornecedor',
                               lambda: consulta):
            resposta = self.client.post(
                f'/configuracao/fornecedores/{self.pa.id}/usar-fornecedor-cnpj',
                follow_redirects=True)

        self.assertEqual(resposta.status_code, 200)
        texto = self._texto(self._html(resposta))
        self.assertIn('Vínculo aplicado', texto)
        self.assertIn('800643', texto)

        atualizado = FornecedorUF.query.filter_by(uf='PA').first()
        self.assertEqual(atualizado.codfornec, 800643)
        self.assertEqual(atualizado.fornecedor, 'SEFAZ PA')
        self.assertEqual(atualizado.cnpj_situacao, vinculo_sefaz.OK)
        self.assertEqual(atualizado.cnpj_vinculado, '05054903000179')
        self.assertFalse(atualizado.pode_usar_fornecedor_winthor())

    def test_ausente_mostra_o_cnpj_a_cadastrar_no_winthor(self):
        pagina = self._html(self.client.get('/configuracao/fornecedores'))

        linha = pagina.xpath("//tr[@data-uf='MA']")[0]
        self.assertEqual(linha.get('data-situacao'), 'AUSENTE')
        self.assertIn('Cadastrar no Winthor: 03.526.252/0001-47', self._texto(linha))

        # E o painel que reúne os CNPJs faltantes (a "orientação" pedida).
        painel = pagina.xpath("//*[@id='card-cnpjs-faltantes']")
        self.assertEqual(len(painel), 1, 'falta o painel de CNPJs a cadastrar')
        texto = self._texto(painel[0])
        self.assertIn('03.526.252/0001-47', texto)
        self.assertNotIn('16.907.746/0001-13', texto, 'só lista o que falta')

    def test_tela_mostra_ok_e_nao_conferido(self):
        self._uf('AC', 800494, None)  # sem CNPJ, nunca conferida
        pagina = self._html(self.client.get('/configuracao/fornecedores'))

        self.assertIn('OK', self._texto(pagina.xpath("//tr[@data-uf='MG']")[0]))
        self.assertIn('Não conferido',
                      self._texto(pagina.xpath("//tr[@data-uf='AC']")[0]))

    def test_post_executa_o_vinculo_e_grava(self):
        # O CNPJ da SEFAZ do MA existe no ERP, mas o vínculo aponta para outro:
        # o POST não pode mexer no cadastro (divergência), só gravar o badge.
        consulta = ConsultaFalsa(
            {'03526252000147': [_fornecedor(800500, '03.526.252/0001-47')]},
            {800481: _fornecedor(800481, '07.467.623/0001-18')},
        )
        with mock.patch.object(vinculo_sefaz, 'ConsultaWinthorFornecedor',
                               lambda: consulta):
            resposta = self.client.post(
                '/configuracao/fornecedores/conferir-cnpj', follow_redirects=True)

        self.assertEqual(resposta.status_code, 200)
        texto = self._texto(self._html(resposta))
        self.assertIn('Conferência de CNPJ da SEFAZ', texto)

        atualizado = FornecedorUF.query.filter_by(uf='MA').first()
        self.assertEqual(atualizado.codfornec, 800481, 'cadastro prevalece')
        self.assertEqual(atualizado.cnpj_situacao, vinculo_sefaz.DIVERGENTE)
        self.assertEqual(atualizado.cnpj_vinculado, '07467623000118')

    def test_post_com_erp_fora_do_ar_avisa_e_nao_quebra(self):
        with mock.patch.object(vinculo_sefaz, 'ConsultaWinthorFornecedor',
                               lambda: ConsultaSemConexao()):
            resposta = self.client.post(
                '/configuracao/fornecedores/conferir-cnpj', follow_redirects=True)

        self.assertEqual(resposta.status_code, 200)
        texto = self._texto(self._html(resposta))
        self.assertIn('Conferência de CNPJ não executada', texto)
        self.assertIn('sem conexão com o Winthor', texto)
        self.assertIsNone(
            FornecedorUF.query.filter_by(uf='MA').first().cnpj_verificado_em,
            'conferência que falhou não pode gravar resultado')

    def test_formulario_tem_o_cnpj_da_sefaz_e_valida_o_dv(self):
        pagina = self._html(self.client.get(f'/configuracao/fornecedores/{self.ma.id}/editar'))
        campo = pagina.xpath("//input[@name='cnpj_sefaz']")
        self.assertEqual(len(campo), 1, 'o cadastro da UF precisa do CNPJ da SEFAZ')
        self.assertEqual(campo[0].get('value'), '03.526.252/0001-47',
                         'CNPJ formatado para leitura humana')
        self.assertIn('Última conferência de CNPJ', self._texto(pagina),
                      'o formulário mostra a última conferência')

        # DV errado: não salva e avisa.
        resposta = self.client.post(
            f'/configuracao/fornecedores/{self.ma.id}/editar',
            data={
                'uf': 'MA', 'codfornec': '800481', 'fornecedor': 'SEFAZ MA',
                'codconta': '100018', 'cnpj_sefaz': '03.526.252/0001-48',
                'ativo': 'on',
            })
        self.assertEqual(resposta.status_code, 200)
        self.assertIn('CNPJ da SEFAZ inválido', self._texto(self._html(resposta)))
        self.assertEqual(
            FornecedorUF.query.filter_by(uf='MA').first().cnpj_sefaz,
            '03526252000147', 'não grave CNPJ com DV errado')

    def test_editar_o_cnpj_descarta_a_conferencia_antiga(self):
        # O usuário corrige o CNPJ da SEFAZ da PA: o resultado anterior
        # (DIVERGENTE) falava de outro CNPJ e não pode continuar na tela.
        self.client.post(
            f'/configuracao/fornecedores/{self.pa.id}/editar',
            data={
                'uf': 'PA', 'codfornec': '800492', 'fornecedor': 'SEFAZ PA',
                'codconta': '100018', 'cnpj_sefaz': '76.416.890/0001-89',
            })
        atualizado = FornecedorUF.query.filter_by(uf='PA').first()
        self.assertEqual(atualizado.cnpj_sefaz, '76416890000189')
        self.assertIsNone(atualizado.cnpj_situacao,
                          'badge de um par antigo não pode continuar')
        self.assertIsNone(atualizado.cnpj_vinculado)
        self.assertEqual(atualizado.codfornec, 800492)

    def test_novo_fornecedor_recusa_uf_duplicada_com_mensagem_clara(self):
        resposta = self.client.post(
            '/configuracao/fornecedores/novo',
            data={
                'uf': 'MG', 'codfornec': '123', 'fornecedor': 'OUTRO',
                'codconta': '100018', 'cnpj_sefaz': '',
            })
        texto = self._texto(self._html(resposta))
        self.assertIn('Já existe fornecedor cadastrado para a UF MG', texto)
        self.assertEqual(FornecedorUF.query.filter_by(uf='MG').count(), 1)


# ---------------------------------------------------------------------------
# E — nada de escrita no Oracle
# ---------------------------------------------------------------------------
class TestQueriesSaoDeLeitura(unittest.TestCase):
    def test_consultas_do_fornecedor_sao_leitura(self):
        for chave in ('buscar_fornecedor_por_cnpj', 'buscar_fornecedor_por_codigo'):
            self.assertIn(chave, QUERIES)
            self.assertEqual(QUERIES[chave]['permissao'], 'LEITURA')
            sql = QUERIES[chave]['sql'].upper()
            for proibido in ('INSERT', 'UPDATE', 'DELETE', 'MERGE'):
                self.assertNotIn(proibido, sql, f'{chave} não pode escrever no ERP')


# ---------------------------------------------------------------------------
# Limpeza
# ---------------------------------------------------------------------------
def tearDownModule():
    if _APP is not None:
        with _APP.app_context():
            db.session.remove()
            db.engine.dispose()
    Config.SQLALCHEMY_DATABASE_URI = _URI_ORIGINAL
    for arquivo in (_BANCO, Path(f'{_BANCO}-wal'), Path(f'{_BANCO}-shm')):
        try:
            arquivo.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == '__main__':
    unittest.main(verbosity=2)
