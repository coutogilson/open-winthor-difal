"""Mínimo de pagamento com acréscimo automático da UF (TO = R$ 3,00).

Caso real (10/12/2026, protocolo 26000611931771, NF 4208): guia TO enviada com
R$ 2,57 foi "Processada com Sucesso" com a observação "Valor minimo conforme
Portaria SEFAZ n. 801/2019, redacao dada pela Portaria SEFAZ n. 703/2026" — a
UF eleva o pagamento a R$ 3,00 sozinha. Diferente do MA (``valorMinimoGuia``),
não há rejeição nem agrupamento: o TO só aceita tipoGnre=0.

Execução:
    python -m unittest tests.test_valor_minimo_pagamento_to -v
"""
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.gnre_uf_config import (  # noqa: E402
    aplicar_retorno_uf,
    aplicar_valor_minimo_pagamento,
    aplicar_vencimento_retorno,
    extrair_valor_codigo_barras,
    limpar_cache,
    obter_valor_minimo_guia,
    obter_valor_minimo_pagamento,
)


def _barras(centavos, ident='6'):
    """Código de arrecadação de 44 dígitos com o valor nas posições 5-15."""
    return '8' + '5' + ident + '0' + f'{centavos:011d}' + '0' * 29


def _guia(uf='TO', valor=2.57, codigo_barras=None):
    return SimpleNamespace(
        id=3241, uf_favorecida=uf, codigo_receita='100102',
        valor_principal=valor, valor_fecp=0, valor_total=valor,
        codigo_barras=codigo_barras, data_vencimento=date(2026, 12, 11),
        is_multi=False,
    )


CODIGO_REAL_4208 = '85800000000030003162634401000026495016200700'

# Retorno do lote da NF 4208 reduzido aos campos usados (sem dados pessoais
# do destinatário). Estrutura igual à do portal: TResultLote_GNRE com ns1.
RETORNO_4208 = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<soapenv:Envelope xmlns:soapenv="http://www.w3.org/2003/05/soap-envelope">'
    '<soapenv:Body><gnreRespostaMsg xmlns="http://www.gnre.pe.gov.br/webservice/GnreResultadoLote">'
    '<ns1:TResultLote_GNRE xmlns:ns1="http://www.gnre.pe.gov.br">'
    '<ns1:ambiente>1</ns1:ambiente><ns1:numeroRecibo>26000611931771</ns1:numeroRecibo>'
    '<ns1:situacaoProcess><ns1:codigo>402</ns1:codigo>'
    '<ns1:descricao>Lote Processado com sucesso</ns1:descricao></ns1:situacaoProcess>'
    '<ns1:resultado><ns1:guia versao="2.00"><ns1:situacaoGuia>0</ns1:situacaoGuia>'
    '<ns1:ufFavorecida>TO</ns1:ufFavorecida><ns1:tipoGnre>0</ns1:tipoGnre>'
    '<ns1:itensGNRE><ns1:item><ns1:receita>100102</ns1:receita>'
    '<ns1:dataVencimento>2026-12-10</ns1:dataVencimento>'
    '<ns1:valor tipo="11">3.00</ns1:valor></ns1:item></ns1:itensGNRE>'
    '<ns1:valorGNRE>3.00</ns1:valorGNRE>'
    f'<ns1:codigoBarras>{CODIGO_REAL_4208}</ns1:codigoBarras>'
    '<ns1:identificadorGuia>420832411</ns1:identificadorGuia>'
    '</ns1:guia></ns1:resultado></ns1:TResultLote_GNRE>'
    '</gnreRespostaMsg></soapenv:Body></soapenv:Envelope>'
)


class TestPerfilTO(unittest.TestCase):
    def setUp(self):
        limpar_cache()

    def test_to_tem_minimo_de_pagamento(self):
        self.assertEqual(obter_valor_minimo_pagamento('TO', '100102'), 3.0)

    def test_to_nao_reserva_nem_agrupa(self):
        # valorMinimoGuia ligaria a reserva ABAIXO_MINIMO e a guia tipoGnre=1,
        # que o TO não aceita.
        self.assertIsNone(obter_valor_minimo_guia('TO', '100102'))

    def test_ma_nao_tem_acrescimo(self):
        self.assertIsNone(obter_valor_minimo_pagamento('MA', '100102'))


class TestExtrairValorCodigoBarras(unittest.TestCase):
    def test_valor_efetivo(self):
        self.assertEqual(extrair_valor_codigo_barras(_barras(300)), 3.0)
        self.assertEqual(extrair_valor_codigo_barras(_barras(1234, '8')), 12.34)

    def test_codigo_real_nf_4208(self):
        # Guia 3241 (produção, protocolo 26000611931771): enviada com 2,57,
        # portal devolveu valorGNRE 3.00 e este código de barras.
        real = CODIGO_REAL_4208
        self.assertEqual(extrair_valor_codigo_barras(real), 3.0)
        guia = _guia(codigo_barras=real)
        self.assertEqual(aplicar_valor_minimo_pagamento(guia), 0.43)
        self.assertEqual(float(guia.valor_total), 3.0)

    def test_sem_valor_efetivo_ou_invalido(self):
        self.assertIsNone(extrair_valor_codigo_barras(_barras(300, '7')))
        self.assertIsNone(extrair_valor_codigo_barras('123'))
        self.assertIsNone(extrair_valor_codigo_barras(None))
        self.assertIsNone(extrair_valor_codigo_barras('2' + _barras(300)[1:]))


class TestAplicarValorMinimoPagamento(unittest.TestCase):
    def setUp(self):
        limpar_cache()

    def test_to_abaixo_do_minimo_usa_valor_do_codigo_de_barras(self):
        guia = _guia(codigo_barras=_barras(300))
        self.assertEqual(aplicar_valor_minimo_pagamento(guia), 0.43)
        self.assertEqual(float(guia.valor_total), 3.0)
        self.assertEqual(guia.valor_principal, 2.57)  # ICMS devido intacto

    def test_to_sem_codigo_de_barras_usa_minimo_do_perfil(self):
        guia = _guia(codigo_barras=None)
        self.assertEqual(aplicar_valor_minimo_pagamento(guia), 0.43)
        self.assertEqual(float(guia.valor_total), 3.0)

    def test_to_acima_do_minimo_nao_muda(self):
        guia = _guia(valor=15.40, codigo_barras=_barras(1540))
        self.assertEqual(aplicar_valor_minimo_pagamento(guia), 0.0)
        self.assertEqual(guia.valor_total, 15.40)

    def test_outra_uf_nao_muda(self):
        guia = _guia(uf='MA', valor=2.57)
        self.assertEqual(aplicar_valor_minimo_pagamento(guia), 0.0)
        self.assertEqual(guia.valor_total, 2.57)


class TestVencimentoRetorno(unittest.TestCase):
    def test_vencimento_recalculado_pela_uf(self):
        guia = _guia()
        self.assertTrue(aplicar_vencimento_retorno(guia, '2026-12-10'))
        self.assertEqual(guia.data_vencimento, date(2026, 12, 10))

    def test_mesmo_vencimento_ou_invalido_nao_muda(self):
        guia = _guia()
        self.assertFalse(aplicar_vencimento_retorno(guia, '2026-12-11'))
        self.assertFalse(aplicar_vencimento_retorno(guia, None))
        self.assertFalse(aplicar_vencimento_retorno(guia, '10/12/2026'))
        self.assertEqual(guia.data_vencimento, date(2026, 12, 11))


class TestRetornoRealNF4208(unittest.TestCase):
    def setUp(self):
        limpar_cache()

    def test_resultado_lote_traz_vencimento_e_valor(self):
        from app.services.gnre_service import GNREService
        resultado = GNREService(ambiente='producao').processar_resultado_lote(RETORNO_4208)
        guia_r = resultado['guias'][0]
        self.assertEqual(guia_r['data_vencimento'], '2026-12-10')
        self.assertEqual(guia_r['valor_gnre'], '3.00')
        self.assertEqual(guia_r['codigo_barras'], CODIGO_REAL_4208)

        guia = _guia(codigo_barras=CODIGO_REAL_4208)
        self.assertEqual(aplicar_retorno_uf(guia, guia_r), 0.43)
        self.assertEqual(float(guia.valor_total), 3.0)
        self.assertEqual(guia.data_vencimento, date(2026, 12, 10))
        self.assertEqual(guia.valor_principal, 2.57)

    def test_retorno_vazio_nao_quebra(self):
        guia = _guia(uf='MA', valor=12.0)
        self.assertEqual(aplicar_retorno_uf(guia, None), 0.0)
        self.assertEqual(guia.data_vencimento, date(2026, 12, 11))


class TestLancamentoComAcrescimo(unittest.TestCase):
    """O PCLANC da guia simples do TO registra o valor pago (R$ 3,00)."""

    def _lancar(self, guia):
        from app.services import lancamento_winthor as mod
        servico = mod.LancamentoWinthorService.__new__(mod.LancamentoWinthorService)
        binds = []
        cursor = MagicMock()
        cursor.execute.side_effect = lambda sql, b: binds.append(b)
        servico.connection = MagicMock()
        servico.connection.cursor.return_value = cursor
        servico.verificar_lancamento_existente = MagicMock(return_value=(False, None))
        servico.get_proximo_lancamento = MagicMock(return_value=113098)
        nota = SimpleNamespace(
            id=1665, numnota=4208, codfilial='2', numtransvenda=1,
            data_emissao=date(2026, 12, 10),
        )
        fornecedor = SimpleNamespace(
            codconta='1', codfornec='1', fornecedor='SEFAZ TO', historico_padrao='',
        )
        params = SimpleNamespace(
            tiplanc='C', tipoparceiro='F', tipopagto='C', moeda='R',
            dvag='*', prest='N', provparcemp='N', agrupado='N',
        )
        with patch('app.services.fcp_separado.valores_gnre_para_nota',
                   return_value=(2.57, 0, 2.57)), \
                patch.object(mod, 'LancamentoWinthor', MagicMock()), \
                patch.object(mod, 'db', MagicMock()), \
                patch.object(mod, 'transacao', MagicMock()):
            servico._inserir_lancamento_nota(guia, nota, fornecedor, params, True)
        return binds[0]

    def test_guia_simples_usa_valor_da_guia(self):
        guia = _guia(codigo_barras=CODIGO_REAL_4208)
        aplicar_retorno_uf(guia, {'data_vencimento': '2026-12-10', 'valor_gnre': '3.00'})
        b = self._lancar(guia)
        self.assertEqual(b['VALOR'], 3.0)
        self.assertEqual(b['DTVENC'], date(2026, 12, 10))

    def test_sem_acrescimo_usa_valor_da_nota(self):
        b = self._lancar(_guia(codigo_barras=CODIGO_REAL_4208))
        self.assertEqual(b['VALOR'], 2.57)


if __name__ == '__main__':
    unittest.main()
