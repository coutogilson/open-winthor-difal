"""
Script para testar conexao com Oracle Winthor (SOMENTE LEITURA)
Uso: python scripts/testar_conexao_oracle.py

ATENCAO: Este script executa APENAS consultas SELECT.
Nao realiza INSERT, UPDATE, DELETE ou DDL.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import oracledb
from dotenv import load_dotenv

# Tenta carregar variaveis do .env (se existir)
load_dotenv()


def _carregar_config_toml():
    """Le credenciais do config/secrets.toml como fallback"""
    config_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'config', 'secrets.toml'
    )
    if not os.path.exists(config_path):
        return {}

    try:
        import toml
        config = toml.load(config_path)
        return config.get('database', {})
    except Exception as e:
        print(f"[AVISO] Erro ao ler secrets.toml: {e}")
        return {}


def obter_credenciais():
    """Obtem credenciais do .env (prioridade) ou secrets.toml (fallback)"""
    db_config = _carregar_config_toml()

    credenciais = {
        'host': os.getenv('ORACLE_HOST', db_config.get('host')),
        'port': int(os.getenv('ORACLE_PORT', db_config.get('port', 1521))),
        'service': os.getenv(
            'ORACLE_SERVICE',
            db_config.get('service_name') or db_config.get('service')
        ),
        'user': os.getenv('ORACLE_USER', db_config.get('user')),
        'password': os.getenv('ORACLE_PASSWORD', db_config.get('password')),
    }

    # Validar campos obrigatorios
    faltando = [k for k, v in credenciais.items() if not v]
    if faltando:
        print("[ERRO] Credenciais incompletas. Campos faltando:")
        for campo in faltando:
            print(f"   - {campo}")
        print("\nConfigure o arquivo .env (use .env.example como base)")
        print("ou verifique o config/secrets.toml")
        sys.exit(1)

    return credenciais


def main():
    print("Testando conexao com Oracle Winthor (SOMENTE LEITURA)...")
    print("=" * 60)

    credenciais = obter_credenciais()
    print(f"   Host: {credenciais['host']}")
    print(f"   Porta: {credenciais['port']}")
    print(f"   Service: {credenciais['service']}")
    print(f"   Usuario: {credenciais['user']}")
    print("-" * 60)

    try:
        # Modo thin (padrao do python-oracledb) - nao requer Oracle Client
        connection = oracledb.connect(
            user=credenciais['user'],
            password=credenciais['password'],
            dsn=oracledb.makedsn(
                host=credenciais['host'],
                port=credenciais['port'],
                service_name=credenciais['service']
            )
        )

        cursor = connection.cursor()

        # Query de teste SEGURA - apenas leitura
        cursor.execute("""
            SELECT SYSDATE,
                   (SELECT COUNT(*) FROM PCCONSUM) as TOTAL_PCCONSUM,
                   USER as USUARIO_CONECTADO
            FROM DUAL
        """)

        result = cursor.fetchone()

        print("\n[OK] CONEXAO BEM SUCEDIDA!")
        print("=" * 60)
        print(f"   Data/Hora do servidor: {result[0]}")
        print(f"   Total registros PCCONSUM: {result[1]}")
        print(f"   Usuario conectado: {result[2]}")
        print("=" * 60)
        print("\n[OK] Teste concluido - nenhum dado foi alterado.")

        cursor.close()
        connection.close()

    except oracledb.Error as e:
        error, = e.args
        print(f"\n[ERRO ORACLE] {error.code} - {error.message}")
        print("\nPossiveis causas:")
        print("  * Host/porta/service incorretos")
        print("  * Credenciais invalidas")
        print("  * Firewall bloqueando acesso (porta 1521)")
        print("  * Banco Oracle Cloud pode exigir wallet/TLS")
        sys.exit(1)

    except Exception as e:
        print(f"\n[ERRO INESPERADO] {str(e)}")
        sys.exit(1)


if __name__ == '__main__':
    main()