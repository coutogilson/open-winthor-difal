"""Testes da rejeição DEFINITIVA da UF (erro 326) — 02/12/2026, NF 4029/PE.

Contexto: a receita 100102 em PE só é aceita pelo webservice com no mínimo 5
itens de pagamento; abaixo disso a UF manda gerar a "GNRE SIMPLES" no Portal
GNRE (motivo 326). O sistema reagia como se fosse erro transitório: reconsultava
o protocolo até o teto (20), CANCELAVA a guia e gerava outra automaticamente —
que voltava com o MESMO 326. Resultado observado na produção: dois lotes
cancelados e um terceiro em erro para a mesma nota.

Regra nova (escolha do usuário em 02/12/2026): ao receber um motivo definitivo,
a guia é marcada ``exige_emissao_manual`` e sai da reconsulta automática; o
caminho passa a ser emitir no Portal GNRE e importar o PDF/TXT
(``test_importacao_guia`` cobre o importador).

Execução:
    python -m unittest tests.test_emissao_manual_326 -v
"""
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

CHAVE_NFE = '31261212345678000209550030000040291391297612'

# Retorno do portal para a guia 4029/PE no lote 26000599677614 (situação 403).
MOTIVO_326 = {
    'codigo': '326',
    'campo': 'tipoGnre',
    'descricao': (
        'Esta receita exige o minimo de 5 itens de pagamento na emissao via '
        'webservice, caso queira gerar uma guia com Documento de Origem abaixo '
        'dessa quantidade, por favor gerar a GNRE SIMPLES atraves do Portal GNRE.'
    ),
}

RESULTADO_326 = {
    'situacao': '403',
    'descricao': 'Lote Processado com pendencias',
    'numero_recibo': '26000599677614',
    'guias': [{
        'situacao_guia': '1',
        'codigo_barras': None,
        'linha_digitavel': None,
        'motivos': [MOTIVO_326],
        'identificador_guia': '402930671',
    }],
}

# Banco em temp/ do próprio projeto (a pasta de temporária do sistema não é
# gravável sob o sandbox do DSH — mesmo motivo do test_notas_ui falhar lá).
_URI_ORIGINAL_MODULO = Config.SQLALCHEMY_DATABASE_URI
_DIR_BANCO = pathlib.Path('temp')
_DIR_BANCO.mkdir(exist_ok=True)
_BANCO = (_DIR_BANCO / 'test_emissao_manual_326.db').resolve()


def tearDownModule():
    Config.SQLALCHEMY_DATABASE_URI = _URI_ORIGINAL_MODULO
    try:
        _BANCO.unlink()
    except OSError:
        # O engine do SQLite ainda pode estar segurando o arquivo no Windows —
        # o arquivo fica em temp/ (fora do controle de versão) e é reescrito.
        pass


class TestClassificacaoDosMotivos(unittest.TestCase):
    """Quais motivos são DEFINITIVOS (só se resolvem no Portal GNRE)."""

    def test_326_e_definitivo(self):
        from app.services.gnre_integracao_service import motivos_exigem_emissao_manual

        self.assertEqual(motivos_exigem_emissao_manual([MOTIVO_326]), ['326'])

    def test_703_e_transitorio(self):
        """703 (falha de validação do retorno da UF) continua na reconsulta."""
        from app.services.gnre_integracao_service import motivos_exigem_emissao_manual

        motivos = [{'codigo': '703', 'campo': '', 'descricao': ''}]
        self.assertEqual(motivos_exigem_emissao_manual(motivos), [])

    def test_sem_motivos(self):
        from app.services.gnre_integracao_service import motivos_exigem_emissao_manual

        self.assertEqual(motivos_exigem_emissao_manual(None), [])
        self.assertEqual(motivos_exigem_emissao_manual([]), [])

    def test_mensagem_orienta_o_portal_e_a_importacao(self):
        from app.services.gnre_integracao_service import mensagem_emissao_manual

        guia = SimpleNamespace(uf_favorecida='PE', codigo_receita='100102')
        texto = mensagem_emissao_manual(guia, [MOTIVO_326])
        self.assertIn('PORTAL GNRE', texto)
        self.assertIn('Registrar guia emitida no portal', texto)
        self.assertIn('PE', texto)
        self.assertIn('100102', texto)
        self.assertIn('326', texto)


class _BaseComBanco(unittest.TestCase):
    """App + SQLite temporário (nunca toca no banco de desenvolvimento)."""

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

        nota = NotaFiscal(
            codfilial='2', numtransvenda=904029, numnota=4029,
            valor_total=12349.44, cliente='CLIENTE PE', uf_destino='PE',
            status='ATIVA', tem_difal=True, valor_difal_total=1667.17,
            valor_fcp_total=0.0, chave_nfe=CHAVE_NFE,
            cnpj_cliente='59470178491', ie_cliente='ISENTO',
            tipo_pessoa_fj='F', codibge_destino='2611606',
            cgc_filial='12345678000209',
        )
        self.db.session.add(nota)
        self.db.session.commit()
        self.nota = nota

    def _guia(self, **extra):
        from app.models.guia_gnre import GuiaGNRE

        dados = dict(
            nota_id=self.nota.id,
            uf_favorecida='PE',
            codigo_receita='100102',
            valor_principal=1667.17,
            valor_total=1667.17,
            status='ERRO',
            ambiente_integracao='producao',
            recibo_lote='26000599677614',
            tentativas_envio=5,
            mensagem_erro='Guia não processada: Código: 326',
        )
        dados.update(extra)
        guia = GuiaGNRE(**dados)
        self.db.session.add(guia)
        self.db.session.commit()
        return guia

    def _servico(self, resultado):
        """Serviço sem Oracle: só o que ``reconsultar_recibo`` usa."""
        from app.services.gnre_integracao_service import GNREIntegracaoService

        servico = GNREIntegracaoService.__new__(GNREIntegracaoService)
        servico.gnre_service = SimpleNamespace(
            consultar_resultado_lote=lambda recibo: resultado
        )
        servico.modo_service = SimpleNamespace(get_ambiente=lambda: 'producao')
        return servico


class TestReconsultaMarcaEmissaoManual(_BaseComBanco):
    """Ao receber 326 a guia para de ser tratada como erro transitório."""

    def test_326_marca_a_guia_e_para_a_reconsulta(self):
        guia = self._guia()
        servico = self._servico(RESULTADO_326)

        retorno = servico.reconsultar_recibo(guia.id, origem='manual')

        self.db.session.expire_all()
        from app.models.guia_gnre import GuiaGNRE
        guia = self.db.session.get(GuiaGNRE, guia.id)

        self.assertEqual(retorno['status'], 'ERRO')
        self.assertTrue(guia.exige_emissao_manual)
        self.assertEqual(guia.status, 'ERRO')
        self.assertIn('PORTAL GNRE', guia.mensagem_erro)
        self.assertIn('326', guia.mensagem_erro)
        # O JSON do retorno continua preservado (auditoria / modal do portal)
        self.assertIn('326', guia.resultado_processamento or '')

    def test_guia_marcada_nao_e_reconsultada_automaticamente(self):
        guia = self._guia(exige_emissao_manual=True)
        servico = self._servico(RESULTADO_326)

        with patch.object(
            servico.gnre_service, 'consultar_resultado_lote'
        ) as consulta:
            retorno = servico.reconsultar_recibo(guia.id, origem='automatica')

        consulta.assert_not_called()
        self.assertTrue(retorno['skipped'])
        # Sem esgotar o teto e sem recriar a guia — era isso que gerava o
        # terceiro lote para a mesma nota.
        self.db.session.expire_all()
        from app.models.guia_gnre import GuiaGNRE
        guia = self.db.session.get(GuiaGNRE, guia.id)
        self.assertEqual(guia.tentativas_envio, 5)
        self.assertEqual(guia.status, 'ERRO')
        self.assertIsNone(guia.motivo_cancelamento)

    def test_fila_da_reconsulta_automatica_exclui_a_guia_marcada(self):
        from app.services.scheduler_service import guias_com_protocolo_pendente

        marcada = self._guia(exige_emissao_manual=True)
        normal = self._guia(recibo_lote='26000599667151')

        na_fila = {g.id for g in guias_com_protocolo_pendente()}
        self.assertIn(normal.id, na_fila)
        self.assertNotIn(marcada.id, na_fila)

    def test_guia_emitida_sem_marca_continua_na_fila(self):
        """Guarda contra o filtro novo: EMITIDA não é reconsultada de qualquer
        forma; a fila olha EM_PROCESSAMENTO/ERRO apenas."""
        from app.services.scheduler_service import guias_com_protocolo_pendente

        emitida = self._guia(status='EMITIDA', codigo_barras='8' * 44)
        na_fila = {g.id for g in guias_com_protocolo_pendente()}
        self.assertNotIn(emitida.id, na_fila)


class TestTelasDaEmissaoManual(_BaseComBanco):
    """A orientação chega à tela (modal "Ver erro" e recibo/protocolo)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app.config['WTF_CSRF_ENABLED'] = False
        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sessao:
            sessao['usuario'] = 'teste'

    def test_ver_erro_expoe_a_marca(self):
        guia = self._guia(exige_emissao_manual=True)
        resposta = self.client.get(f'/notas/{self.nota.id}/erro')
        self.assertEqual(resposta.status_code, 200)
        dados = resposta.get_json()
        guia_json = next(g for g in dados['guias'] if g['guia_id'] == guia.id)
        self.assertTrue(guia_json['exige_emissao_manual'])
        self.assertIn('326', guia_json['mensagem_erro'])

    def test_modal_de_recibo_expoe_a_marca_e_nao_manda_bytes(self):
        """02/12/2026: ``arquivo_pdf`` (BLOB) ia no JSON do modal e o jsonify
        estourava depois de importar uma guia. Agora só vai o indicador."""
        guia = self._guia(exige_emissao_manual=True, arquivo_pdf=b'%PDF-1.4 x')
        resposta = self.client.get(f'/guias/{guia.id}/recibo')
        self.assertEqual(resposta.status_code, 200)
        dados = resposta.get_json()
        self.assertTrue(dados['exige_emissao_manual'])
        self.assertTrue(dados['arquivo_importado'])
        self.assertNotIn('arquivo_pdf', dados)

    def test_guia_normal_nao_vem_marcada(self):
        guia = self._guia()
        resposta = self.client.get(f'/guias/{guia.id}/recibo')
        self.assertFalse(resposta.get_json()['exige_emissao_manual'])


class TestTemplateOrientacao(unittest.TestCase):
    """Contrato mínimo da tela: a orientação existe nos dois modais."""

    TEMPLATE = pathlib.Path('app/templates/notas/listar.html').read_text(encoding='utf-8')

    def test_modal_de_recibo_mostra_a_orientacao(self):
        self.assertIn('d.exige_emissao_manual', self.TEMPLATE)
        self.assertIn('Esta receita não é emitida pelo webservice', self.TEMPLATE)

    def test_modal_ver_erro_mostra_a_orientacao(self):
        self.assertIn('g.exige_emissao_manual', self.TEMPLATE)


if __name__ == '__main__':
    unittest.main(verbosity=2)
