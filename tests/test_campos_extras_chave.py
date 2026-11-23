"""Testes do campoExtra de chave de acesso por ambiente (243 / 260).

Contexto (23/10/2026), nota 2121 (SE/100102) em HOMOLOGAÇÃO:

1ª tentativa — portal respondeu **243** "O Campo Extra 'Chave de Acesso do
CTe/CTe-OS' (Codigo: '94') deve ser informado" porque o XML saía sem
``<camposExtras>``: o CSV de homologação cadastra o campo 94 com título
só-CTe e o ``resolver_valor`` devolvia ``nota.chave_cte`` (vazia numa nota de
NF-e).

2ª tentativa — com fallback para ``chave_nfe`` o portal respondeu **260**
"Modelo do documento eletronico invalido no Campo Extra ... (Codigo: '94')":
ele valida o **modelo** do documento na chave (NF-e = 55, CTe = 57). Ou seja,
em homologação o campo 94 só aceita chave de CTe — uma nota de NF-e **não é
emitível** nesse canal. Em produção o mesmo campo é o 77 ("NFe ou CTe") e
recebe a chave da NF-e normalmente.

Comportamento definido: campo título só-CTe usa SOMENTE ``chave_cte`` (sem
inventar fallback) e, quando fica sem valor, o bloco é omitido com AVISO no log
— a recusa da UF (243) é o desfecho honesto; mandar a chave de NF-e apenas
troca 243 por 260.

Execução:
    python -m unittest tests.test_campos_extras_chave -v
"""
import contextlib
import io
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

CHAVE_NFE = '31260812345678000209550030000021211107208637'   # modelo 55
CHAVE_CTE = '31260812345678000209570010000012341107208638'   # modelo 57


def _fake_nota(chave_nfe=CHAVE_NFE, chave_cte=None, data_emissao=date(2026, 8, 4)):
    return SimpleNamespace(
        id=553,
        numnota=2121,
        codfilial='2',
        cgc_filial='12345678000190',
        uf_destino='SE',
        tipo_pessoa_fj='F',
        cnpj_cliente='78299632587',
        ie_cliente='ISENTO',
        cliente='BRUNO FREIRE DE ARAUJO',
        codibge_destino='2800308',
        data_emissao=data_emissao,
        valor_difal_total=19.82,
        valor_fcp_total=1.64,
        valor_total=21.46,
        chave_nfe=chave_nfe,
        chave_cte=chave_cte,
        numtransvenda=61134,
    )


class TestCampoExtraChave(unittest.TestCase):
    """Campo de chave de acesso por ambiente (SE: 94 homolog / 77 produção)."""

    # ------------------------------------------------------------------
    # Homologação — campo 94 exige chave de CTe
    # ------------------------------------------------------------------
    def test_homologacao_se_usa_chave_cte_no_campo_94(self):
        """Nota com chave de CTe → campo 94 recebe a chave do CTe."""
        from app.services.campos_adicionais import (
            campos_obrigatorios,
            montar_campos_extras_xml,
            resolver_valor,
        )

        campos = campos_obrigatorios('SE', '100102', 'homologacao')
        self.assertEqual([c.codigo for c in campos], ['94'])

        nota = _fake_nota(chave_cte=CHAVE_CTE)
        self.assertEqual(resolver_valor(campos[0], nota), CHAVE_CTE)

        bloco = montar_campos_extras_xml('SE', '100102', 'homologacao', nota)
        self.assertIn('<codigo>94</codigo>', bloco)
        self.assertIn(f'<valor>{CHAVE_CTE}</valor>', bloco)

    def test_homologacao_se_nota_nfe_omite_campo_94_com_aviso(self):
        """Nota de NF-e (sem CTe): não inventa valor — omite e avisa no log."""
        from app.services.campos_adicionais import (
            campos_obrigatorios,
            montar_campos_extras_xml,
            resolver_valor,
        )

        campo = campos_obrigatorios('SE', '100102', 'homologacao')[0]
        nota = _fake_nota()  # chave_cte = None
        self.assertEqual(resolver_valor(campo, nota), '',
                         'não deve usar a chave da NF-e no campo de CTe (erro 260)')

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            bloco = montar_campos_extras_xml('SE', '100102', 'homologacao', nota)

        self.assertEqual(bloco, '')
        saida = buffer.getvalue()
        self.assertIn('AVISO', saida)
        self.assertIn('94', saida)
        self.assertIn('modelo 57', saida, 'o aviso deve explicar o 260')

    # ------------------------------------------------------------------
    # Produção — campo 77 aceita a chave da NF-e
    # ------------------------------------------------------------------
    def test_producao_se_usa_campo_77_com_chave_nfe(self):
        """Produção: campo 77 ("NFe ou CTe") com a chave da NF-e."""
        from app.services.campos_adicionais import (
            campos_obrigatorios,
            montar_campos_extras_xml,
            resolver_valor,
        )

        campos = campos_obrigatorios('SE', '100102', 'producao')
        self.assertEqual([c.codigo for c in campos], ['77'])

        nota = _fake_nota()
        self.assertEqual(resolver_valor(campos[0], nota), CHAVE_NFE)

        bloco = montar_campos_extras_xml('SE', '100102', 'producao', nota)
        self.assertIn('<codigo>77</codigo>', bloco)
        self.assertIn(f'<valor>{CHAVE_NFE}</valor>', bloco)

    # ------------------------------------------------------------------
    # XML completo
    # ------------------------------------------------------------------
    def test_xml_se_producao_valido_com_campo_77(self):
        """Lote SE produção: referência pelo vencimento + campoExtra 77."""
        import app.services.gnre_service as gs
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote

        old_cnpj, old_ie = Config.GNRE_CNPJ, Config.GNRE_IE
        old_obter = gs.obter_ufs_referencia_vencimento
        old_get_ie = gs.FilialUF.get_ie
        old_get_dados = gs.FiliaisService.get_dados_filial
        Config.GNRE_CNPJ = '12345678000190'
        Config.GNRE_IE = '3679453050165'
        gs.obter_ufs_referencia_vencimento = staticmethod(lambda: ['SE'])
        gs.FilialUF.get_ie = staticmethod(lambda *a, **k: '3679453050165')
        gs.FiliaisService.get_dados_filial = staticmethod(lambda cod: SimpleNamespace(
            cnpj='12345678000190',
            razao_social='EMITENTE TESTE LTDA',
            endereco='RUA TESTE 100',
            uf='SE',
            codmunicipio='2800308',
            cep='49000000',
        ))
        try:
            nota = _fake_nota()
            guia = SimpleNamespace(
                id=2240,
                nota_id=nota.id,
                nota=nota,
                uf_favorecida='SE',
                codigo_receita='100102',
                valor_principal=19.82,
                valor_fecp=1.64,
                valor_total=21.46,
                data_vencimento=date(2026, 10, 24),
                is_multi=False,
            )
            xml_bytes = GNREService(ambiente='producao').gerar_xml_lote([guia])
            xml_texto = xml_bytes.decode('utf-8')

            self.assertIn('<mes>10</mes>', xml_texto, 'referência = mês do vencimento')
            self.assertIn('<codigo>77</codigo>', xml_texto)
            self.assertIn(f'<valor>{CHAVE_NFE}</valor>', xml_texto)
            self.assertNotIn('<codigo>94</codigo>', xml_texto)

            resultado = validar_xml_lote(xml_bytes)
            self.assertTrue(resultado['valido'], msg='\n'.join(resultado['erros']))
        finally:
            Config.GNRE_CNPJ, Config.GNRE_IE = old_cnpj, old_ie
            gs.obter_ufs_referencia_vencimento = old_obter
            gs.FilialUF.get_ie = old_get_ie
            gs.FiliaisService.get_dados_filial = old_get_dados

    def test_xml_se_homologacao_nota_nfe_sem_campos_extras(self):
        """Homologação: XML sai sem ``<camposExtras>`` (não há chave de CTe)."""
        import app.services.gnre_service as gs
        from app.services.gnre_service import GNREService

        old_cnpj, old_ie = Config.GNRE_CNPJ, Config.GNRE_IE
        old_obter = gs.obter_ufs_referencia_vencimento
        old_get_ie = gs.FilialUF.get_ie
        old_get_dados = gs.FiliaisService.get_dados_filial
        Config.GNRE_CNPJ = '12345678000190'
        Config.GNRE_IE = '3679453050165'
        gs.obter_ufs_referencia_vencimento = staticmethod(lambda: ['SE'])
        gs.FilialUF.get_ie = staticmethod(lambda *a, **k: '3679453050165')
        gs.FiliaisService.get_dados_filial = staticmethod(lambda cod: SimpleNamespace(
            cnpj='12345678000190',
            razao_social='EMITENTE TESTE LTDA',
            endereco='RUA TESTE 100',
            uf='SE',
            codmunicipio='2800308',
            cep='49000000',
        ))
        try:
            nota = _fake_nota()
            guia = SimpleNamespace(
                id=2240,
                nota_id=nota.id,
                nota=nota,
                uf_favorecida='SE',
                codigo_receita='100102',
                valor_principal=19.82,
                valor_fecp=1.64,
                valor_total=21.46,
                data_vencimento=date(2026, 10, 24),
                is_multi=False,
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                xml_texto = GNREService(ambiente='homologacao').gerar_xml_lote(
                    [guia]).decode('utf-8')

            self.assertNotIn('<camposExtras>', xml_texto)
            self.assertNotIn('<codigo>94</codigo>', xml_texto)
            self.assertIn('<mes>10</mes>', xml_texto)
            self.assertIn('AVISO', buffer.getvalue())
        finally:
            Config.GNRE_CNPJ, Config.GNRE_IE = old_cnpj, old_ie
            gs.obter_ufs_referencia_vencimento = old_obter
            gs.FilialUF.get_ie = old_get_ie
            gs.FiliaisService.get_dados_filial = old_get_dados


if __name__ == '__main__':
    unittest.main(verbosity=2)
