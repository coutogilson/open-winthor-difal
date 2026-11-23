"""Sistema de Modo de Operação - 4 combinações (Execução × Ambiente)."""
from enum import Enum
from datetime import datetime
import json
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Compatibilidade retroativa: modos antigos -> *_HOMOLOGACAO
_MAPEAMENTO_RETROATIVO = {
    'AUTOMATICO': 'AUTOMATICO_HOMOLOGACAO',
    'AUTOMATICO_HOMOLOGACAO': 'AUTOMATICO_HOMOLOGACAO',
    'AUTOMATICO_PRODUCAO': 'AUTOMATICO_PRODUCAO',
    'MANUAL': 'MANUAL_HOMOLOGACAO',
    'MANUAL_HOMOLOGACAO': 'MANUAL_HOMOLOGACAO',
    'MANUAL_PRODUCAO': 'MANUAL_PRODUCAO',
    'HOMOLOGACAO': 'MANUAL_HOMOLOGACAO',
}


class ModoOperacao(Enum):
    MANUAL_HOMOLOGACAO = 'MANUAL_HOMOLOGACAO'
    MANUAL_PRODUCAO = 'MANUAL_PRODUCAO'
    AUTOMATICO_HOMOLOGACAO = 'AUTOMATICO_HOMOLOGACAO'
    AUTOMATICO_PRODUCAO = 'AUTOMATICO_PRODUCAO'


class GerenciadorModo:
    """
    Gerencia o modo de operação (execução × ambiente).

    ``modo_atual`` é lido do disco a cada acesso, de modo que todos os
    blueprints (integracao, dashboard, guias, etc.) reflitam sempre o modo
    salvo em ``config/modo_operacao.json`` — mesmo depois de uma alteração
    feita em outra rota ou processo. Evita o problema de instâncias em memória
    manterem valores obsoletos.
    """

    def __init__(self):
        self.config_path = os.path.join(BASE_DIR, 'config', 'modo_operacao.json')

    @property
    def modo_atual(self) -> ModoOperacao:
        return self._carregar_modo()

    def _carregar_modo(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                modo_str = _MAPEAMENTO_RETROATIVO.get(
                    data.get('modo', 'MANUAL'), 'MANUAL_HOMOLOGACAO'
                )
                return ModoOperacao(modo_str)
            except (json.JSONDecodeError, KeyError, ValueError):
                return ModoOperacao.MANUAL_HOMOLOGACAO
        return ModoOperacao.MANUAL_HOMOLOGACAO  # Padrão seguro

    def _salvar_modo(self, modo: ModoOperacao):
        os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        with open(self.config_path, 'w', encoding='utf-8') as f:
            json.dump({
                'modo': modo.value,
                'atualizado_em': datetime.now().isoformat()
            }, f, indent=2)

    def alterar_modo(self, novo_modo: ModoOperacao):
        self._salvar_modo(novo_modo)
        return True

    def is_automatico(self):
        return self.modo_atual in (
            ModoOperacao.AUTOMATICO_HOMOLOGACAO,
            ModoOperacao.AUTOMATICO_PRODUCAO,
        )

    def is_manual(self):
        return self.modo_atual in (
            ModoOperacao.MANUAL_HOMOLOGACAO,
            ModoOperacao.MANUAL_PRODUCAO,
        )

    def is_producao(self):
        return self.modo_atual in (
            ModoOperacao.MANUAL_PRODUCAO,
            ModoOperacao.AUTOMATICO_PRODUCAO,
        )

    def is_homologacao(self):
        return self.modo_atual in (
            ModoOperacao.MANUAL_HOMOLOGACAO,
            ModoOperacao.AUTOMATICO_HOMOLOGACAO,
        )

    def get_ambiente(self) -> str:
        return 'producao' if self.is_producao() else 'homologacao'

    def get_execucao(self) -> str:
        return 'automatico' if self.is_automatico() else 'manual'

    def pode_executar(self, operacao: str) -> bool:
        """Verifica se operação pode ser executada no modo atual."""
        if self.is_automatico():
            return True
        elif self.is_manual():
            return operacao in ['sync', 'emitir_teste', 'consultar', 'lancar', 'processar']
        return False