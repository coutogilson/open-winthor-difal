"""
Script para inicializar/criar tabelas do SQLite e dados padrão.
Uso: python scripts/inicializar_banco.py

Este script é um ATALHO para a inicialização automática que já ocorre
ao rodar ``python run.py``. Ele apenas chama ``create_app(seed_verbose=True)``,
que cria as tabelas e insere os dados padrão (parâmetros de lançamento +
fornecedores SEFAZ por UF, carregados do config/config.toml), exibindo
o progresso no console.

Se o banco ainda não existir, basta rodar ``python run.py`` — a aplicação
criará tudo sozinha na primeira execução.
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app

print("Inicializando banco de dados SQLite...")
print("=" * 50)

# Cria tabelas + dados padrão (com saída no console via seed_verbose=True)
app = create_app(seed_verbose=True)

print("=" * 50)
print("Banco de dados inicializado com sucesso!")
print("Inicie o sistema com: python run.py")