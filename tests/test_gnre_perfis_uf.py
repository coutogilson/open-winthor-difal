"""Testes dos perfis GNRE por UF (config/gnre_uf/<receita>/<UF>.json).

Regressões cobertas (10/11/2026):

- **CE 253 "Referencia do tributo nao informada"**: o perfil da CE dizia
  ``referencia.exigido = "N"``, então o XML saía sem ``<referencia>`` e o
  portal invalidava a guia (nota 3532). A consulta oficial GnreConfigUF em
  produção diz ``exigePeriodoReferencia = S``.
- **valorMinimoGuia apagado**: ``scripts/gerar_config_uf_json.py`` regenera o
  perfil só com o que o portal informa, e o mínimo de guia (MA = R$ 10) é
  configurado à mão — a regeneração o apagava em silêncio. O script passou a
  preservar campos manuais.

Execução:
    python -m unittest tests.test_gnre_perfis_uf -v
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PERFIS_DIR = os.path.join(RAIZ, 'config', 'gnre_uf', '100102')

CHAVES_OBRIGATORIAS = [
    'meta', 'documentoOrigem', 'detalhamentoReceita', 'produto', 'referencia',
    'dataVencimento', 'dataPagamento', 'convenio', 'valorFecp', 'valorExigido',
    'contribuinteDestinatario', 'camposAdicionais', 'aceitaPgPix', 'tiposGnre',
]


def carregar(uf):
    with open(os.path.join(PERFIS_DIR, f'{uf}.json'), encoding='utf-8') as arquivo:
        return json.load(arquivo)


def ufs_disponiveis():
    return sorted(
        nome[:-5] for nome in os.listdir(PERFIS_DIR) if nome.endswith('.json')
    )


class TestPerfisUf(unittest.TestCase):
    """Contrato mínimo de todos os perfis."""

    def test_existem_perfis(self):
        self.assertGreaterEqual(len(ufs_disponiveis()), 20)

    def test_todos_tem_as_chaves_esperadas(self):
        for uf in ufs_disponiveis():
            with self.subTest(uf=uf):
                perfil = carregar(uf)
                faltando = [c for c in CHAVES_OBRIGATORIAS if c not in perfil]
                self.assertEqual(faltando, [], f'{uf} sem {faltando}')

    def test_exigencias_sao_s_ou_n(self):
        for uf in ufs_disponiveis():
            perfil = carregar(uf)
            for chave in ('dataVencimento', 'dataPagamento', 'convenio',
                          'valorFecp', 'contribuinteDestinatario', 'aceitaPgPix'):
                with self.subTest(uf=uf, chave=chave):
                    self.assertIn(str(perfil[chave]).upper(), ('S', 'N', 'O'))

    def test_referencia_bem_formada(self):
        for uf in ufs_disponiveis():
            referencia = carregar(uf)['referencia']
            with self.subTest(uf=uf):
                self.assertIn(str(referencia['exigido']).upper(), ('S', 'N'))
                self.assertIsInstance(referencia['periodos'], list)
                self.assertIn(str(referencia['parcela']).upper(), ('S', 'N'))


class TestRegressoes(unittest.TestCase):
    """Casos concretos que já quebraram emissão em produção."""

    def test_ce_exige_periodo_de_referencia(self):
        """Nota 3532/CE (10/11/2026): sem <referencia> o portal devolve 253."""
        self.assertEqual(carregar('CE')['referencia']['exigido'], 'S')

    def test_ma_mantem_o_valor_minimo_de_guia(self):
        """MA = R$ 10,00 é campo manual — a regeneração do perfil não pode apagar."""
        perfil = carregar('MA')
        self.assertIn('valorMinimoGuia', perfil)
        self.assertEqual(float(perfil['valorMinimoGuia']), 10.0)

    def test_ufs_que_nao_exigem_referencia_continuam_sem(self):
        """Contraprova: a correção não pode ligar referencia em todo mundo."""
        sem_referencia = [
            uf for uf in ufs_disponiveis() if carregar(uf)['referencia']['exigido'] == 'N'
        ]
        self.assertTrue(sem_referencia, 'todas as UFs exigindo referencia é suspeito')


if __name__ == '__main__':
    unittest.main(verbosity=2)
