"""Testes do identificadorGuia por tentativa e do motivo de falha da UF.

Contexto (07/11/2026, NF 3424/RR — guia 2254):

- O portal DEDUPLICA o lote pelo ``identificadorGuia``: reenviar a mesma guia
  com o mesmo identificador devolve o LOTE ANTERIOR (recepção 100 com o recibo
  antigo) e o reenvio não produz efeito nenhum.
- A guia voltou ``situacaoGuia=3`` com motivo ``703`` e ``<descricao>`` VAZIA.
  O motivo era descartado na mensagem persistida, então a tela só mostrava
  "Falha na comunicação com a UF" — o código 703 só aparecia consultando o WS.
- ``xml_envio``/``xml_retorno`` existiam no modelo e nunca eram gravados, então
  não havia payload nem retorno bruto para diagnóstico.

Execução:
    python -m unittest tests.test_gnre_identificador_envio -v
"""
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

CHAVE_NFE = '31261112345678000209550030000034241926851110'


def _fake_nota(numnota=3424, uf_destino='RR'):
    """Nota fiscal fake (SimpleNamespace) com os atributos usados no XML."""
    return SimpleNamespace(
        id=numnota,
        numnota=numnota,
        codfilial='2',
        cgc_filial='12345678000209',
        uf_destino=uf_destino,
        tipo_pessoa_fj='F',
        cnpj_cliente='44718322200',
        ie_cliente='ISENTO',
        cliente='CLIENTE TESTE',
        codibge_destino='1400100',
        data_emissao=date(2026, 11, 6),
        valor_difal_total=45.90,
        valor_fcp_total=0.0,
        valor_total=353.08,
        chave_nfe=CHAVE_NFE,
        chave_cte='',
        numtransvenda=9000,
    )


def _fake_guia(nota, guia_id=2255, tentativas=0, status='ERRO'):
    """Guia fake (simples) com os atributos usados no XML e no envio."""
    return SimpleNamespace(
        id=guia_id,
        nota_id=getattr(nota, 'id', None),
        nota=nota,
        uf_favorecida='RR',
        codigo_receita='100102',
        valor_principal=45.90,
        valor_fecp=0.0,
        valor_total=45.90,
        data_vencimento=date(2026, 11, 8),
        is_multi=False,
        status=status,
        codigo_barras=None,
        tentativas_envio=tentativas,
        xml_envio=None,
        xml_retorno=None,
        numero_controle='',
    )


class _BaseGnreTest(unittest.TestCase):
    """Stubs dos serviços de Oracle/SQLite usados na montagem do XML."""

    @classmethod
    def setUpClass(cls):
        import app.services.gnre_service as gs
        cls._gs = gs
        cls._old_cnpj = Config.GNRE_CNPJ
        Config.GNRE_CNPJ = '12345678000209'

        cls._old_get_ie = gs.FilialUF.get_ie
        cls._old_get_dados = gs.FiliaisService.get_dados_filial
        cls._old_obter_ufs = gs.obter_ufs_referencia_vencimento
        cls._old_data_venc = gs.data_vencimento_gnre

        # Vencimento fixo: data_vencimento_gnre() lê o overlay (DB) e exigiria
        # um app context no teste.
        gs.data_vencimento_gnre = lambda: date(2026, 11, 8)

        gs.FilialUF.get_ie = staticmethod(lambda *a, **k: None)
        gs.FiliaisService.get_dados_filial = staticmethod(lambda cod: SimpleNamespace(
            cnpj='12345678000209',
            razao_social='EMPRESA EXEMPLO DE COMERCIO E SERVICOS ',
            endereco='RUA FRANCISCO DE ALMEIDA,',
            uf='MG',
            codmunicipio='3160702',
            cep='36080320',
        ))
        gs.obter_ufs_referencia_vencimento = staticmethod(lambda: ['SE'])

    @classmethod
    def tearDownClass(cls):
        Config.GNRE_CNPJ = cls._old_cnpj
        cls._gs.FilialUF.get_ie = cls._old_get_ie
        cls._gs.FiliaisService.get_dados_filial = cls._old_get_dados
        cls._gs.obter_ufs_referencia_vencimento = cls._old_obter_ufs
        cls._gs.data_vencimento_gnre = cls._old_data_venc


class TestIdentificadorGuia(_BaseGnreTest):
    """identificadorGuia = <numnota><guia.id><tentativa>, no máximo 10 dígitos."""

    def test_carrega_a_tentativa(self):
        nota = _fake_nota()
        # Não enviada (0): formato histórico, sem sufixo
        self.assertEqual(
            self._gs.identificador_guia(_fake_guia(nota, tentativas=0), nota),
            '34242255'
        )
        self.assertEqual(
            self._gs.identificador_guia(_fake_guia(nota, tentativas=1), nota),
            '342422551'
        )
        self.assertEqual(
            self._gs.identificador_guia(_fake_guia(nota, tentativas=2), nota),
            '342422552'
        )

    def test_cada_tentativa_muda_o_identificador(self):
        """Regressão do reenvio inócuo: identificador não pode repetir."""
        nota = _fake_nota()
        idents = {
            self._gs.identificador_guia(_fake_guia(nota, tentativas=t), nota)
            for t in range(0, 10)
        }
        self.assertEqual(len(idents), 10, 'identificador repetido em tentativas diferentes')

    def test_guias_diferentes_da_mesma_nota_nao_colidem(self):
        nota = _fake_nota()
        a = self._gs.identificador_guia(_fake_guia(nota, guia_id=2254), nota)
        b = self._gs.identificador_guia(_fake_guia(nota, guia_id=2255), nota)
        self.assertNotEqual(a, b)

    def test_respeita_limite_de_10_digitos_do_xsd(self):
        nota = _fake_nota(numnota=123456789)
        ident = self._gs.identificador_guia(_fake_guia(nota, guia_id=12345, tentativas=7), nota)
        self.assertLessEqual(len(ident), 10)
        self.assertTrue(ident.isdigit())
        # Fallback mais curto: id + tentativa
        self.assertEqual(ident, '123457')

    def test_sem_nota_usa_id_da_guia(self):
        self.assertEqual(
            self._gs.identificador_guia(_fake_guia(None, guia_id=2255, tentativas=1), None),
            '22551'
        )

    def test_xml_do_lote_usa_o_identificador_com_tentativa(self):
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote

        servico = GNREService(ambiente='producao')
        nota = _fake_nota()
        xml_bytes = servico.gerar_xml_lote([_fake_guia(nota, tentativas=1)])

        self.assertIn(b'<identificadorGuia>342422551</identificadorGuia>', xml_bytes)
        resultado = validar_xml_lote(xml_bytes)
        self.assertTrue(resultado['valido'], msg='\n'.join(resultado['erros']))


class TestMotivosComunicacaoUf(_BaseGnreTest):
    """O motivo da falha da UF tem de chegar na mensagem e no retorno bruto."""

    def test_motivo_sem_descricao_usa_rotulo_do_quadro_iii(self):
        linhas = self._gs.formatar_motivos([{'codigo': '703', 'descricao': ''}])
        self.assertEqual(linhas, ['Código: 703 (Falha na comunicação com a UF)'])

    def test_motivo_com_descricao_e_campo(self):
        linhas = self._gs.formatar_motivos([
            {'codigo': '243', 'campo': 'campoExtra', 'descricao': 'Campo Extra deve ser informado'}
        ])
        self.assertEqual(
            linhas, ['Código: 243 | Campo: campoExtra | Descrição: Campo Extra deve ser informado']
        )

    def test_sem_motivos_nao_gera_linha(self):
        self.assertEqual(self._gs.formatar_motivos(None), [])
        self.assertEqual(self._gs.formatar_motivos([]), [])
        self.assertEqual(self._gs.formatar_motivos([{'codigo': '', 'descricao': ''}]), [])

    def test_envio_individual_preserva_motivo_e_xmls(self):
        """Guia 2254/RR: 403 + situacaoGuia 3 + 703 sem descrição."""
        from app.services.gnre_service import GNREService

        servico = GNREService(ambiente='producao')
        nota = _fake_nota()
        guia = _fake_guia(nota, tentativas=0)

        resposta_recepcao = {
            'sucesso': True,
            'recibo': '26000553860985',
            'data_hora_recibo': '2026-11-07 10:57:00',
            'tempo_estimado': '0',
            '_xml_retorno': '<soapenv:Envelope>RECEPCAO</soapenv:Envelope>',
        }
        resposta_processamento = {
            'situacao': '403',
            'descricao': 'Lote Processado com pendencias',
            'numero_recibo': '26000553860985',
            'guias': [{
                'situacao_guia': '3',
                'codigo_barras': None,
                'motivos': [{'codigo': '703', 'descricao': '', 'campo': None}],
            }],
        }

        with patch.object(GNREService, 'enviar_lote', return_value=resposta_recepcao), \
                patch.object(GNREService, 'consultar_resultado_lote', return_value=resposta_processamento), \
                patch('time.sleep'):
            retorno = servico.emitir_gnre_individual(guia, autorizar_envio=True)

        self.assertFalse(retorno['sucesso'])
        self.assertEqual(retorno['situacao'], 'ERRO_COMUNICACAO')
        self.assertIn('Código: 703', retorno['erro'])
        self.assertIn('Falha na comunicação com a UF', retorno['erro'])
        self.assertEqual(retorno['motivos'][0]['codigo'], '703')

        # tentativa contada no envio (entra no identificadorGuia)
        self.assertEqual(guia.tentativas_envio, 1)
        self.assertIn('<identificadorGuia>342422551</identificadorGuia>', guia.xml_envio)
        # payload e retorno bruto persistidos para diagnóstico
        self.assertEqual(guia.xml_retorno, '<soapenv:Envelope>RECEPCAO</soapenv:Envelope>')

    def test_envio_agrupado_preserva_xml_bruto(self):
        from app.services.gnre_service import GNREService

        servico = GNREService(ambiente='producao')
        nota = _fake_nota()
        guias = [_fake_guia(nota, guia_id=2255), _fake_guia(nota, guia_id=2256)]

        resposta_recepcao = {
            'sucesso': True,
            'recibo': '26000553860999',
            '_xml_retorno': '<soapenv:Envelope>LOTE</soapenv:Envelope>',
        }
        resposta_processamento = {
            'situacao': '402',
            'descricao': 'Lote processado com sucesso',
            'numero_recibo': '26000553860999',
            'guias': [{'situacao_guia': '0', 'codigo_barras': '12345678901234567890'}],
        }

        with patch.object(GNREService, 'enviar_lote', return_value=resposta_recepcao), \
                patch.object(GNREService, 'consultar_resultado_lote', return_value=resposta_processamento), \
                patch('time.sleep'):
            retornos = servico.emitir_lote_agrupado(guias, autorizar_envio=True)

        self.assertEqual(len(retornos), 2)
        for guia in guias:
            self.assertEqual(guia.xml_retorno, '<soapenv:Envelope>LOTE</soapenv:Envelope>')
            self.assertIn('<identificadorGuia>', guia.xml_envio)
        # identificadores distintos por guia, ambos com a tentativa
        self.assertIn('<identificadorGuia>342422551</identificadorGuia>', guias[0].xml_envio)
        self.assertIn('<identificadorGuia>342422561</identificadorGuia>', guias[1].xml_envio)


if __name__ == '__main__':
    unittest.main(verbosity=2)
