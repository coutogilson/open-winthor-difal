"""Regressão NF 4178/BA (09/12/2026) — cancelamento não integrado.

Sintoma: a NF foi cancelada no Winthor, mas o sistema manteve a nota como
ATIVA e seguiu gerando/reconsultando guias GNRE (guia 3169 cancelada pelo
usuário → 3211 → 3221 EM_PROCESSAMENTO → …).

Causa raiz (provada nos logs desde 10/11/2026): ``verificar_cancelamentos``
montava UM ``IN (:ntv_0, ..., :ntv_N)`` com todas as notas ATIVAS. Ao passar
de 1.000 ativas (backup de 09/12: 1.644), toda verificação estourava
ORA-01795 no Oracle e nenhuma nota cancelada era detectada — o erro era
engolido pelo fluxo automático ("Aviso: falha na verificação…") e a emissão
seguia.

Estes testes protegem:
1. o fatiamento em lotes ≤ 900 binds por consulta (com >1.000 ativas, a nota
   cancelada no SEGUNDO lote é encontrada e nota+guia viram CANCELADA);
2. a reconsulta automática/manual de guia cuja nota já está CANCELADA:
   cancela localmente, sem consultar o portal e sem regenerar guia.

Execução:
    python -m unittest tests.test_verificar_cancelamentos -v
"""
import os
import pathlib
import sys
import unittest
from datetime import date
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

_DIR_BANCO = pathlib.Path('temp')
_DIR_BANCO.mkdir(exist_ok=True)
_BANCO = (_DIR_BANCO / 'test_verificar_cancelamentos.db').resolve()
_URI_ORIGINAL_MODULO = Config.SQLALCHEMY_DATABASE_URI


def tearDownModule():
    Config.SQLALCHEMY_DATABASE_URI = _URI_ORIGINAL_MODULO
    try:
        _BANCO.unlink()
    except OSError:
        pass


class _CursorFalso:
    """Cursor Oracle falso: devolve a linha cancelada se o alvo estiver no lote."""

    COLUNAS = ('NUMNOTA', 'NUMTRANSVENDA', 'CODFILIAL', 'DTCANCEL', 'OBS')

    def __init__(self, conexao):
        self.conexao = conexao
        self.description = [(c,) for c in self.COLUNAS]
        self._linhas = []

    def execute(self, query, params):
        self.conexao.executadas.append((query, dict(params)))
        alvos = {v for k, v in params.items() if k.startswith('ntv_')}
        self._linhas = [
            (4178, 77299, '2', date(2026, 12, 9), 'cancelada no ERP')
        ] if 77299 in alvos else []

    def fetchall(self):
        return self._linhas

    def close(self):
        pass


class _ConexaoFalsa:
    def __init__(self):
        self.executadas = []
        self._cursor = _CursorFalso(self)

    def cursor(self):
        return self._cursor


class _BaseComBanco(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._uri_original = Config.SQLALCHEMY_DATABASE_URI
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{_BANCO.as_posix()}'
        from app import create_app, db
        cls.db = db
        cls.app = create_app()
        cls.ctx = cls.app.app_context()
        cls.ctx.push()

    @classmethod
    def tearDownClass(cls):
        cls.db.session.remove()
        cls.db.drop_all()
        cls.ctx.pop()
        Config.SQLALCHEMY_DATABASE_URI = cls._uri_original

    def setUp(self):
        from app.models.guia_gnre import GuiaGNRE
        from app.models.nota_fiscal import NotaFiscal

        self.db.session.query(GuiaGNRE).delete()
        self.db.session.query(NotaFiscal).delete()
        self.db.session.commit()

        # A NF 4178 do incidente: filial 2, NUMTRANSVENDA 77299, BA.
        self.nota = NotaFiscal(
            codfilial='2', numtransvenda=77299, numnota=4178,
            valor_total=47.96, cliente='DEOLINDA MOTTA DOS SANTOS',
            uf_destino='BA', status='ATIVA', tem_difal=True,
            valor_difal_total=7.91, valor_fcp_total=0.0,
            chave_nfe='31261212345678000209550030000041781210156124',
            cnpj_cliente='35207167049', ie_cliente='ISENTO',
            codibge_destino='2927408', municipio_destino='SALVADOR',
            cgc_filial='12345678000209',
        )
        self.db.session.add(self.nota)
        self.db.session.commit()

        self.guia = GuiaGNRE(
            nota_id=self.nota.id, uf_favorecida='BA', codigo_receita='100102',
            valor_principal=7.91, valor_total=7.91,
            status='EM_PROCESSAMENTO', ambiente_integracao='producao',
            recibo_lote='26000610114382', tentativas_envio=16,
            situacao_lote_codigo='400',
            mensagem_erro='Lote ainda em processamento no portal.',
        )
        self.db.session.add(self.guia)
        self.db.session.commit()


class TestVerificarCancelamentosEmLotes(_BaseComBanco):
    def test_mais_de_mil_ativas_e_detectada_em_lotes_de_900(self):
        from app.models.nota_fiscal import NotaFiscal
        from app.services.winthor_sync import WinthorSyncService

        # >1.000 notas ATIVAS: o IN único era ORA-01795 garantido. A nota
        # alvo entra por último — cai no segundo lote de 900.
        massa = [
            NotaFiscal(
                codfilial='2', numtransvenda=900000 + i, numnota=10000 + i,
                valor_total=10.0, cliente='FILLER', uf_destino='BA',
                status='ATIVA', tem_difal=True, valor_difal_total=1.0,
                valor_fcp_total=0.0,
            )
            for i in range(1001)
        ]
        self.db.session.add_all(massa)
        self.db.session.commit()

        servico = WinthorSyncService.__new__(WinthorSyncService)
        conexao = _ConexaoFalsa()
        servico.pool = None
        servico.conectar = lambda: conexao
        servico.liberar_conexao = lambda conexao: None

        canceladas = servico.verificar_cancelamentos()

        # Nenhuma consulta pode passar do teto do Oracle.
        self.assertGreaterEqual(len(conexao.executadas), 2)
        for _query, params in conexao.executadas:
            binds = [k for k in params if k.startswith('ntv_')]
            self.assertLessEqual(len(binds), 900)
            self.assertGreaterEqual(len(binds), 1)

        self.assertEqual([n.id for n in canceladas], [self.nota.id])

        self.db.session.expire_all()
        from app.models.guia_gnre import GuiaGNRE
        nota = self.db.session.get(NotaFiscal, self.nota.id)
        guia = self.db.session.get(GuiaGNRE, self.guia.id)
        self.assertEqual(nota.status, 'CANCELADA')
        self.assertEqual(guia.status, 'CANCELADA')
        self.assertIn('cancelada no Winthor', guia.motivo_cancelamento)
        self.assertIn('09/12/2026', guia.motivo_cancelamento)


class TestReconsultaDeNotaCancelada(_BaseComBanco):
    def _servico(self):
        from app.services.gnre_integracao_service import GNREIntegracaoService

        servico = GNREIntegracaoService.__new__(GNREIntegracaoService)

        def consultar(recibo):  # pragma: no cover - não pode ser chamado
            raise AssertionError('portal GNRE consultado para nota cancelada')

        servico.gnre_service = SimpleNamespace(consultar_resultado_lote=consultar)
        servico.modo_service = SimpleNamespace(get_ambiente=lambda: 'producao')
        return servico

    def test_reconsulta_cancela_local_sem_portal_e_sem_regenerar(self):
        from app.models.guia_gnre import GuiaGNRE

        self.nota.status = 'CANCELADA'
        self.db.session.commit()
        total_guias = self.db.session.query(GuiaGNRE).count()

        retorno = self._servico().reconsultar_recibo(
            self.guia.id, origem='automatica'
        )

        self.db.session.expire_all()
        guia = self.db.session.get(GuiaGNRE, self.guia.id)
        self.assertEqual(guia.status, 'CANCELADA')
        self.assertIn('cancelada no Winthor', guia.motivo_cancelamento)
        # Sem gastar tentativa e sem gerar guia nova — era o loop da NF 4178.
        self.assertEqual(guia.tentativas_envio, 16)
        self.assertEqual(
            self.db.session.query(GuiaGNRE).count(), total_guias
        )
        self.assertEqual(retorno['status'], 'CANCELADA')
        self.assertTrue(retorno['skipped'])
