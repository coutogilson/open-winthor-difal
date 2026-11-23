"""O ``config/config.toml`` publicado tem de ser TOML VÁLIDO.

Regressão de 23/11/2026: ``autorizar_envio_producao = True`` (estilo Python)
NÃO é TOML válido — TOML só aceita ``true``/``false`` minúsculos. O carregador
engolia o erro e o processo subia com TODOS os valores nos padrões do código:
outro banco SQLite (``data/gnre.db``), trava de envio fechada e receita/UF
ignoradas — sem nenhum aviso. O sintoma visível era "GNRE criada como
pendente" sem motivo.

Execução:
    python -m unittest tests.test_config_toml -v
"""
import tomllib
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CONFIG_TOML = RAIZ / 'config' / 'config.toml'


class ConfigTomlValido(unittest.TestCase):
    def _carregar(self):
        with open(CONFIG_TOML, 'rb') as arquivo:
            return tomllib.load(arquivo)

    def test_parseia_sem_erro(self):
        dados = self._carregar()
        self.assertIn('gnre', dados, 'secao [gnre] ausente no config.toml')

    def test_booleanos_sao_tipos_booleanos(self):
        gnre = self._carregar()['gnre']
        for chave in ('autorizar_envio_homologacao', 'autorizar_envio_producao'):
            self.assertIsInstance(
                gnre[chave], bool,
                f'{chave} deve ser true/false (minusculos), nao string/numero',
            )

    def test_guarda_de_envio_nasce_fechado(self):
        """O snapshot público não pode sair com envio em produção liberado."""
        gnre = self._carregar()['gnre']
        self.assertFalse(
            gnre['autorizar_envio_producao'],
            'config.toml publico deve manter autorizar_envio_producao = false; '
            'libere pela tela /configuracao/parametros (overlay no banco local).',
        )

    def test_booleano_nao_confunde_string_false_com_true(self):
        from config.config import _booleano

        self.assertIs(_booleano(True, False, 'x'), True)
        self.assertIs(_booleano(False, True, 'x'), False)
        self.assertIs(_booleano('false', True, 'x'), False)
        self.assertIs(_booleano('true', False, 'x'), True)
        with self.assertRaises(RuntimeError):
            _booleano('talvez', False, 'x')


if __name__ == '__main__':
    unittest.main()
