"""Testes da referência GNRE por UF (mês/ano do VENCIMENTO x da NOTA).

Contexto (23/10/2026): a SEFAZ-SE rejeita o lote com

    700 - Referencia deve ser a mesma do vencimento informado
    campo: item_referencia

quando ``referencia.mes/ano`` difere do mês/ano do ``dataVencimento``. Como a
regra vigente desde 17/09/2026 é ``vencimento = data atual + N``
(``config_runtime.data_vencimento_gnre``), toda guia SE de nota de mês
anterior passou a falhar (851 rejeições em produção, notas 2121/2124/2130).

Solução: parâmetro ``gnre_ufs_referencia_vencimento`` (overlay/config.toml,
editável em /configuracao/parametros). UFs listadas usam o mês/ano do
vencimento; as demais continuam usando o mês/ano da data de emissão da nota.

Execução:
    python -m unittest tests.test_referencia_uf_vencimento -v
    # ou
    python tests/test_referencia_uf_vencimento.py
"""
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace

# Adiciona a raiz do projeto ao path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

CHAVE_NFE_VALIDA = '31260812345678000209550030000021211107208637'  # 44 dígitos


def _fake_nota(numnota, data_emissao, uf_destino='SE', valor_difal=10.0):
    """Nota fiscal fake (SimpleNamespace) com os atributos usados no XML."""
    return SimpleNamespace(
        id=numnota,
        numnota=numnota,
        codfilial='2',
        cgc_filial='12345678000190',
        uf_destino=uf_destino,
        tipo_pessoa_fj='F',
        cnpj_cliente='78299632587',
        ie_cliente='ISENTO',
        cliente='CLIENTE TESTE',
        codibge_destino='2800308',
        data_emissao=data_emissao,
        valor_difal_total=valor_difal,
        valor_fcp_total=0.0,
        valor_total=100.0,
        chave_nfe=CHAVE_NFE_VALIDA,
        chave_cte='',
        numtransvenda=9000 + numnota,
    )


def _fake_guia(nota, uf='SE', data_vencimento=date(2026, 10, 23), is_multi=False, guia_id=900):
    """Guia fake (simples ou multi) com os atributos usados no XML."""
    guia = SimpleNamespace(
        id=guia_id,
        nota_id=getattr(nota, 'id', None),
        nota=nota,
        uf_favorecida=uf,
        codigo_receita='100102',
        valor_principal=float(getattr(nota, 'valor_difal_total', 0) or 0),
        valor_fecp=0.0,
        valor_total=float(getattr(nota, 'valor_difal_total', 0) or 0),
        data_vencimento=data_vencimento,
        is_multi=is_multi,
    )
    return guia


class TestReferenciaPorUf(unittest.TestCase):
    """UFs configuradas usam o vencimento; as demais usam a nota."""

    @classmethod
    def setUpClass(cls):
        cls._old_cnpj = Config.GNRE_CNPJ
        cls._old_ie = Config.GNRE_IE
        Config.GNRE_CNPJ = '12345678000190'
        Config.GNRE_IE = '3679453050165'

        import app.services.gnre_service as gs
        cls._gs = gs
        # Stubs dos serviços que dependem de Oracle/SQLite
        gs.FilialUF.get_ie = staticmethod(lambda *a, **k: '3679453050165')
        gs.FiliaisService.get_dados_filial = staticmethod(lambda cod: SimpleNamespace(
            cnpj='12345678000190',
            razao_social='EMITENTE TESTE LTDA',
            endereco='RUA TESTE 100',
            uf='SE',
            codmunicipio='2800308',
            cep='49000000',
        ))
        # Parâmetro do overlay não é acessível sem app/DB no teste: força SE.
        cls._old_obter = gs.obter_ufs_referencia_vencimento
        gs.obter_ufs_referencia_vencimento = staticmethod(lambda: ['SE'])

    @classmethod
    def tearDownClass(cls):
        Config.GNRE_CNPJ = cls._old_cnpj
        Config.GNRE_IE = cls._old_ie
        cls._gs.obter_ufs_referencia_vencimento = cls._old_obter

    # ------------------------------------------------------------------
    # XML gerado (gerar_xml_lote)
    # ------------------------------------------------------------------
    def test_se_usa_mes_ano_do_vencimento(self):
        """SE: nota de 08/2026 + vencimento 23/10/2026 → referencia 10/2026."""
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote

        servico = GNREService(ambiente='producao')
        nota = _fake_nota(2121, date(2026, 8, 4))
        guia = _fake_guia(nota, uf='SE', data_vencimento=date(2026, 10, 23))

        xml_bytes = servico.gerar_xml_lote([guia])
        xml_texto = xml_bytes.decode('utf-8')

        self.assertIn('<mes>10</mes>', xml_texto)
        self.assertIn('<ano>2026</ano>', xml_texto)
        self.assertNotIn('<mes>08</mes>', xml_texto, 'SE não deve mandar o mês da nota')
        self.assertIn('<dataVencimento>2026-10-23</dataVencimento>', xml_texto)
        self.assertIn('<periodo>0</periodo>', xml_texto)

        resultado = validar_xml_lote(xml_bytes)
        self.assertTrue(resultado['valido'], msg='\n'.join(resultado['erros']))

    def test_uf_fora_da_lista_usa_mes_da_nota(self):
        """BA (fora do parâmetro): referencia continua sendo 08/2026."""
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote

        servico = GNREService(ambiente='producao')
        nota = _fake_nota(2100, date(2026, 8, 4), uf_destino='BA')
        guia = _fake_guia(nota, uf='BA', data_vencimento=date(2026, 10, 23))

        xml_bytes = servico.gerar_xml_lote([guia])
        xml_texto = xml_bytes.decode('utf-8')

        self.assertIn('<mes>08</mes>', xml_texto)
        self.assertIn('<ano>2026</ano>', xml_texto)
        self.assertNotIn('<mes>10</mes>', xml_texto)

        resultado = validar_xml_lote(xml_bytes)
        self.assertTrue(resultado['valido'], msg='\n'.join(resultado['erros']))

    def test_se_multi_documentos_um_unico_periodo(self):
        """Guia multi SE com notas de meses diferentes → 1 período (vencimento)."""
        from app.services.gnre_service import GNREService

        servico = GNREService(ambiente='producao')
        nota1 = _fake_nota(1001, date(2026, 8, 4))
        nota2 = _fake_nota(1002, date(2026, 9, 15))
        guia = _fake_guia(nota1, uf='SE', data_vencimento=date(2026, 10, 23),
                          is_multi=True, guia_id=901)
        guia.notas_vinculadas = lambda: [nota1, nota2]
        guia.valor_principal = 20.0
        guia.valor_total = 20.0

        xml_texto = servico.gerar_xml_lote([guia]).decode('utf-8')

        self.assertEqual(xml_texto.count('<item>'), 2)
        self.assertEqual(xml_texto.count('<mes>10</mes>'), 2,
                         'os dois itens devem usar o mês do vencimento')
        self.assertNotIn('<mes>08</mes>', xml_texto)
        self.assertNotIn('<mes>09</mes>', xml_texto)

    # ------------------------------------------------------------------
    # Helper puro _periodo_referencia
    # ------------------------------------------------------------------
    def test_periodo_referencia_bases(self):
        """(mes, ano) sai do vencimento quando configurado; senão da nota."""
        from app.services.gnre_service import GNREService

        nota = _fake_nota(1, date(2026, 8, 4))

        # Vencimento como date e como string YYYY-MM-DD
        self.assertEqual(
            GNREService._periodo_referencia(nota, date(2026, 10, 23), True),
            ('10', '2026')
        )
        self.assertEqual(
            GNREService._periodo_referencia(nota, '2026-10-23', True),
            ('10', '2026')
        )
        # Base = nota
        self.assertEqual(
            GNREService._periodo_referencia(nota, date(2026, 10, 23), False),
            ('08', '2026')
        )
        # Sem vencimento: cai para a nota (nunca mês sem ano)
        self.assertEqual(
            GNREService._periodo_referencia(nota, '', True),
            ('08', '2026')
        )
        # Nota sem data de emissão e sem vencimento: vazio
        nota_sem_data = _fake_nota(2, None)
        self.assertEqual(
            GNREService._periodo_referencia(nota_sem_data, '', True),
            ('', '')
        )
        # Nota sem data de emissão, mas com vencimento e UF configurada
        self.assertEqual(
            GNREService._periodo_referencia(nota_sem_data, '2026-10-23', True),
            ('10', '2026')
        )

    # ------------------------------------------------------------------
    # Default de produção (deploy preserva o config.toml do servidor)
    # ------------------------------------------------------------------
    def test_overlay_vazio_cai_no_default_do_codigo(self):
        """Overlay gravado em branco não desliga a regra da SE."""
        import app.services.config_runtime as cr
        from config.config import Config

        antigo_default = Config.GNRE_UFS_REFERENCIA_VENCIMENTO
        antigo_get_list = cr.get_list
        Config.GNRE_UFS_REFERENCIA_VENCIMENTO = ['SE']
        cr.get_list = lambda chave, fallback=None: []
        try:
            self.assertEqual(cr.obter_ufs_referencia_vencimento(), ['SE'])
        finally:
            Config.GNRE_UFS_REFERENCIA_VENCIMENTO = antigo_default
            cr.get_list = antigo_get_list

    def test_default_do_config_inclui_se(self):
        """O default vive no código: o config.toml do servidor é preservado no deploy."""
        from config.config import Config

        self.assertIn('SE', Config.GNRE_UFS_REFERENCIA_VENCIMENTO)


if __name__ == '__main__':
    unittest.main(verbosity=2)
