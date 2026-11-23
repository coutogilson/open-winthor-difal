"""Testes da guia multi-documentos GNRE (tipoGnre=1 — Múltiplos Documentos de Origem).

Objetivo da feature: UFs com valor mínimo de guia (ex.: MA R$ 10,00 — configurado
via ``valorMinimoGuia`` no perfil ``config/gnre_uf/100102/MA.json``) precisam
agrupar duas ou mais notas em UMA guia (tipoGnre=1) em vez de emitir "0"/nota
individual (rejeitada pelo portal com erro 700).

Este teste valida a geração do XML multi-item em ``GNREService.gerar_xml_lote``:
- ``tipoGnre=1``;
- N itens (um por nota vinculada), cada um com seu ``documentoOrigem``;
- ``valorGNRE`` = soma dos valores individuais;
- ``identificadorGuia`` = numnota da âncora (maior numnota) + id da guia;
- XML válido contra o XSD oficial (lote_gnre_v2.00.xsd).

Execução (sem dependências extras):
    python -m unittest tests.test_gnre_multi_documentos -v
    # ou
    python tests/test_gnre_multi_documentos.py
"""
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace

# Adiciona a raiz do projeto ao path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

CHAVE_NFE_VALIDA = '35260812345678000190550010000010011234567890'  # 44 dígitos


def _fake_nota(numnota, valor_difal):
    """Nota fiscal fake (SimpleNamespace) com os atributos usados pelo XML."""
    return SimpleNamespace(
        id=numnota,
        numnota=numnota,
        codfilial='1',
        cgc_filial='12345678000190',
        uf_destino='MA',
        tipo_pessoa_fj='J',
        cnpj_cliente='12345678000190',
        ie_cliente='123456789',
        cliente='CLIENTE TESTE LTDA',
        codibge_destino='2100000',
        data_emissao=date(2026, 8, 5),
        valor_difal_total=valor_difal,
        valor_fcp_total=0.0,
        valor_total=1000.0,
        chave_nfe=CHAVE_NFE_VALIDA,
        chave_cte='',
        numtransvenda=9000 + numnota,
    )


class TestGuiaMultiDocumentos(unittest.TestCase):
    """Valida a geração do XML da guia multi-documentos (tipoGnre=1)."""

    @classmethod
    def setUpClass(cls):
        # Emitente padrão (independente de .env)
        cls._old_cnpj = Config.GNRE_CNPJ
        cls._old_ie = Config.GNRE_IE
        Config.GNRE_CNPJ = '12345678000190'
        Config.GNRE_IE = '123456789'

        # Stubs dos serviços que dependem de Oracle/SQLite
        import app.services.gnre_service as gs
        gs.FilialUF.get_ie = staticmethod(lambda *a, **k: '123456789')
        gs.FiliaisService.get_dados_filial = staticmethod(lambda cod: SimpleNamespace(
            cnpj='12345678000190',
            razao_social='EMITENTE TESTE LTDA',
            endereco='RUA TESTE 100',
            uf='MA',
            codmunicipio='2100000',
            cep='65000000',
        ))

    @classmethod
    def tearDownClass(cls):
        Config.GNRE_CNPJ = cls._old_cnpj
        Config.GNRE_IE = cls._old_ie

    def _montar_guia_multi(self, notas, guia_id=555):
        """Monta uma guia multi fake (is_multi=True) com vínculos N:N."""
        nota_ancora = max(notas, key=lambda n: n.numnota)
        guia = SimpleNamespace(
            id=guia_id,
            nota_id=nota_ancora.id,
            nota=nota_ancora,
            uf_favorecida='MA',
            codigo_receita='100102',
            valor_principal=float(nota_ancora.valor_difal_total),
            valor_fecp=0.0,
            valor_total=sum(float(n.valor_difal_total) for n in notas),
            data_vencimento=date(2026, 9, 1),
            is_multi=True,
        )
        # Reproduz o comportamento do modelo GuiaGNRE.notas_vinculadas()
        guia.notas_vinculadas = lambda: list(notas)
        return guia

    def test_xml_multi_2_itens_tipognre_1(self):
        """2 notas abaixo do mínimo (6+6) → tipoGnre=1, 2 itens, soma 12.00."""
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote

        servico = GNREService(ambiente='producao')
        nota1 = _fake_nota(1001, 6.00)
        nota2 = _fake_nota(1002, 6.00)
        guia = self._montar_guia_multi([nota1, nota2])

        xml_bytes = servico.gerar_xml_lote([guia])
        xml_texto = xml_bytes.decode('utf-8')

        # Estrutura esperada
        self.assertIn('<tipoGnre>1</tipoGnre>', xml_texto, 'tipoGnre deve ser 1 (múltiplos documentos)')
        self.assertEqual(xml_texto.count('<item>'), 2, 'deve haver 1 <item> por nota vinculada')
        # Cada item com seu documentoOrigem (MA = tipo 10, valor = numnota)
        self.assertIn('<documentoOrigem tipo="10">1001</documentoOrigem>', xml_texto)
        self.assertIn('<documentoOrigem tipo="10">1002</documentoOrigem>', xml_texto)
        # Soma dos itens = valorGNRE
        self.assertIn('<valor tipo="11">6.00</valor>', xml_texto)
        self.assertIn('<valorGNRE>12.00</valorGNRE>', xml_texto)
        # identificadorGuia = numnota da âncora (maior) + id da guia
        self.assertIn('<identificadorGuia>1002555</identificadorGuia>', xml_texto)

        # Validação contra o XSD oficial
        resultado = validar_xml_lote(xml_bytes)
        self.assertTrue(resultado['valido'], msg='\n'.join(resultado['erros']))

    def test_xml_multi_3_itens_guia_simples_referencia(self):
        """3 notas → 3 itens; guia simples continua tipoGnre=0 com 1 item."""
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote

        servico = GNREService(ambiente='producao')
        notas = [_fake_nota(2001 + i, 4.00) for i in range(3)]
        guia = self._montar_guia_multi(notas, guia_id=777)

        xml_bytes = servico.gerar_xml_lote([guia])
        xml_texto = xml_bytes.decode('utf-8')

        self.assertIn('<tipoGnre>1</tipoGnre>', xml_texto)
        self.assertEqual(xml_texto.count('<item>'), 3)
        self.assertIn('<valorGNRE>12.00</valorGNRE>', xml_texto)
        self.assertIn('<identificadorGuia>2003777</identificadorGuia>', xml_texto)

        resultado = validar_xml_lote(xml_bytes)
        self.assertTrue(resultado['valido'], msg='\n'.join(resultado['erros']))

        # Guia SIMPLES (is_multi=False): tipoGnre=0 e apenas 1 item
        guia_simples = SimpleNamespace(
            id=888,
            nota_id=notas[0].id,
            nota=notas[0],
            uf_favorecida='MA',
            codigo_receita='100102',
            valor_principal=4.0,
            valor_fecp=0.0,
            valor_total=4.0,
            data_vencimento=date(2026, 9, 1),
            is_multi=False,
        )
        xml_simples = servico.gerar_xml_lote([guia_simples]).decode('utf-8')
        self.assertIn('<tipoGnre>0</tipoGnre>', xml_simples)
        self.assertEqual(xml_simples.count('<item>'), 1)
        self.assertIn('<identificadorGuia>2001888</identificadorGuia>', xml_simples)

        resultado_simples = validar_xml_lote(servico.gerar_xml_lote([guia_simples]))
        self.assertTrue(resultado_simples['valido'], msg='\n'.join(resultado_simples['erros']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
