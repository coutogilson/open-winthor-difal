"""Precedência das filiais usadas na integração — decisão de 23/11/2026.

Pedido do usuário: *"vazio = todas"*. A regra passou a ser:

1. seleção salva em ``/configuracao/filiais``;
2. ``[filiais] codigos`` do ``config.toml``;
3. **os dois vazios = TODAS as filiais do ERP** (cache ``filiais_dados``
   primeiro; Oracle só quando o cache está vazio).

O que está medido aqui:

  A. a precedência dos três níveis;
  B. o caminho "todas do ERP": cache sem tocar no Oracle, e Oracle quando o
     cache está vazio;
  C. falha do ERP devolve lista vazia — e a sincronização falha com mensagem
     que manda configurar, em vez de processar só a filial 1 em silêncio
     (era o antigo ``or ['1']``).

Roda contra SQLite temporário e Oracle FALSO (nada de ERP nos testes).

Execução:
    python -m unittest tests.test_filiais_ativas -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from config.config import Config  # noqa: E402

# Banco isolado ANTES de criar a aplicação (create_app lê a URI da config).
_DIR_BANCO = RAIZ / 'data'
_BANCO = _DIR_BANCO / '.teste-filiais-ativas.db'
_URI_ORIGINAL = Config.SQLALCHEMY_DATABASE_URI
for _arquivo in (_BANCO, Path(f'{_BANCO}-wal'), Path(f'{_BANCO}-shm')):
    _arquivo.unlink(missing_ok=True)
Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{_BANCO.as_posix()}'

from app import create_app, db  # noqa: E402
from app.models.configuracao import ConfiguracaoSistema, FilialDados  # noqa: E402
from app.services import filiais_service  # noqa: E402
from app.services.filiais_service import FiliaisService  # noqa: E402

_APP = None


def _app():
    global _APP
    if _APP is None:
        _APP = create_app()
    return _APP


class PrecedenciaFiliais(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        cls.ctx = cls.app.app_context()
        cls.ctx.push()

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        cls.ctx.pop()
        Config.SQLALCHEMY_DATABASE_URI = _URI_ORIGINAL
        for arquivo in (_BANCO, Path(f'{_BANCO}-wal'), Path(f'{_BANCO}-shm')):
            try:
                arquivo.unlink(missing_ok=True)
            except OSError:
                pass

    def setUp(self):
        db.session.query(FilialDados).delete()
        ConfiguracaoSistema.query.filter_by(
            chave=filiais_service.CHAVE_FILIAIS).delete()
        db.session.commit()
        self._config_original = Config.FILIAIS
        Config.FILIAIS = []

    def tearDown(self):
        Config.FILIAIS = self._config_original

    # ---------------------------------------------------------------- A
    def test_selecao_salva_vence_o_config(self):
        FiliaisService.set_filiais_ativas(['1', '2'])
        db.session.commit()
        Config.FILIAIS = ['9']
        self.assertEqual(FiliaisService.get_filiais_ativas(), ['1', '2'])

    def test_config_vence_quando_nao_ha_selecao(self):
        Config.FILIAIS = ['3']
        self.assertEqual(FiliaisService.get_filiais_ativas(), ['3'])

    def test_salvar_vazio_volta_para_a_regra_de_baixo(self):
        FiliaisService.set_filiais_ativas(['1', '2'])
        db.session.commit()
        FiliaisService.set_filiais_ativas([])
        db.session.commit()
        Config.FILIAIS = ['8']
        self.assertEqual(FiliaisService.get_filiais_ativas(), ['8'])

    # ---------------------------------------------------------------- B
    def test_sem_selecao_e_sem_config_usa_o_cache_sem_tocar_no_oracle(self):
        for codigo in ('1', '2'):
            FilialDados.upsert(codigo, {'razao_social': f'FILIAL {codigo}'})
        db.session.commit()

        with mock.patch.object(
            FiliaisService, 'listar_filiais_oracle',
            side_effect=AssertionError('Oracle nao deve ser consultado com cache cheio'),
        ):
            self.assertEqual(FiliaisService.get_filiais_ativas(), ['1', '2'])

    def test_cache_vazio_consulta_o_oracle(self):
        with mock.patch.object(
            FiliaisService, 'listar_filiais_oracle',
            return_value=[{'codigo': '4'}, {'codigo': '5'}],
        ) as oracle:
            self.assertEqual(FiliaisService.get_filiais_ativas(), ['4', '5'])
            oracle.assert_called_once_with(com_dados_extras=False)

    def test_falha_do_erp_devolve_lista_vazia(self):
        with mock.patch.object(
            FiliaisService, 'listar_filiais_oracle', return_value=[],
        ):
            self.assertEqual(FiliaisService.get_filiais_ativas(), [])

    # ---------------------------------------------------------------- C
    def test_sincronizacao_falha_com_mensagem_quando_nao_ha_filial(self):
        from app.services.winthor_sync import WinthorSyncService

        servico = WinthorSyncService()
        with mock.patch.object(
            FiliaisService, 'get_filiais_ativas', return_value=[],
        ):
            with self.assertRaises(RuntimeError) as contexto:
                servico.sincronizar_notas_difal('2026-11-01', '2026-11-23')

        mensagem = str(contexto.exception)
        self.assertIn('Nenhuma filial', mensagem)
        self.assertIn('/configuracao/filiais', mensagem)


if __name__ == '__main__':
    unittest.main()
