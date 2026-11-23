"""Serviço de filiais do ERP (PCFILIAL).

Consulta as filiais ativas no Oracle (SOMENTE LEITURA) e gerencia a
seleção das filiais usadas na integração, persistida na tabela local
``configuracoes_sistema`` (chave ``filiais_ativas``, formato CSV).

Também sincroniza os dados de cada filial (CNPJ, endereço, UF, município)
na tabela local ``filiais_dados`` (modelo ``FilialDados``) — usados no XML
GNRE como ``contribuinteEmitente`` (razaoSocial, endereco, municipio, uf).
"""
import oracledb

from app import db
from app.models.configuracao import ConfiguracaoSistema, FilialDados
from app.services.query_registry import QUERY_LISTAR_FILIAIS
from config.config import Config

CHAVE_FILIAIS = 'filiais_ativas'


class FiliaisService:
    """Consulta e gerencia filiais ativas do ERP."""

    # ------------------------------------------------------------------
    # Consulta Oracle (SOMENTE LEITURA)
    # ------------------------------------------------------------------
    @staticmethod
    def listar_filiais_oracle(com_dados_extras=True):
        """Consulta as filiais ativas no Oracle (PCFILIAL).

        Returns:
            list de dicts ``[{'codigo', 'razaosocial', 'cgc', 'endereco',
            'uf', 'cidade', 'codmunicipio'}, ...]`` em ordem de código.
            Em caso de erro de conexão, retorna lista vazia (o chamador
            exibe mensagem amigável).

        Args:
            com_dados_extras: se True (padrão), inclui os campos extras
                (CNPJ, endereço, UF, município) — necessários para o XML GNRE.
        """
        connection = None
        try:
            connection = oracledb.connect(
                user=Config.ORACLE_USER,
                password=Config.ORACLE_PASSWORD,
                dsn=oracledb.makedsn(
                    host=Config.ORACLE_HOST,
                    port=Config.ORACLE_PORT,
                    service_name=Config.ORACLE_SERVICE
                )
            )
            cursor = connection.cursor()
            cursor.execute(QUERY_LISTAR_FILIAIS)
            colunas = [c[0] for c in cursor.description]
            registros = [dict(zip(colunas, row)) for row in cursor.fetchall()]
            cursor.close()

            filiais = []
            for reg in registros:
                item = {
                    'codigo': str(reg.get('CODIGO') or '').strip(),
                    'razaosocial': str(reg.get('RAZAOSOCIAL') or '').strip(),
                }
                if com_dados_extras:
                    item.update({
                        'cgc': str(reg.get('CGC') or '').strip(),
                        'endereco': str(reg.get('ENDERECO') or '').strip(),
                        'uf': str(reg.get('UF') or '').strip().upper(),
                        'cidade': str(reg.get('CIDADE') or '').strip(),
                        'codmunicipio': str(reg.get('CODMUNICIPIO') or '').strip(),
                        'cep': str(reg.get('CEP') or '').strip(),
                    })
                filiais.append(item)
            return filiais
        except oracledb.Error as e:
            error, = e.args
            print(f"Erro Oracle ao listar filiais: {error.code} - {error.message}")
            return []
        except Exception as e:
            print(f"Erro ao listar filiais: {str(e)}")
            return []
        finally:
            if connection:
                try:
                    connection.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Cache local dos dados da filial (FilialDados)
    # ------------------------------------------------------------------
    @staticmethod
    def sincronizar_dados_filiais():
        """
        Consulta as filiais no Oracle e atualiza o cache local (filiais_dados).

        É chamado na sincronização de notas (para garantir que os dados do
        emitente estejam disponíveis) e na tela /configuracao/filiais.

        Returns:
            int: número de filiais sincronizadas (0 em caso de erro).
        """
        filiais = FiliaisService.listar_filiais_oracle(com_dados_extras=True)
        if not filiais:
            return 0

        for filial in filiais:
            FilialDados.upsert(
                filial['codigo'],
                {
                    'razao_social': filial.get('razaosocial'),
                    'cnpj': filial.get('cgc'),
                    'endereco': filial.get('endereco'),
                    'uf': filial.get('uf'),
                    'cidade': filial.get('cidade'),
                    'codmunicipio': filial.get('codmunicipio'),
                    'cep': filial.get('cep'),
                }
            )
        try:
            db.session.commit()
            return len(filiais)
        except Exception as e:
            db.session.rollback()
            print(f"Erro ao salvar dados de filiais no SQLite: {str(e)}")
            return 0

    @staticmethod
    def get_dados_filial(codfilial):
        """Retorna os dados (cacheado) de uma filial, ou None."""
        return FilialDados.get_dados(codfilial)

    @staticmethod
    def ultima_sincronizacao_cache():
        """Data/hora da última sincronização do cache local (ou None).

        Usada pela tela /configuracao/filiais para indicar o quão recente
        está a lista quando ela vem do cache (Oracle indisponível).
        """
        reg = FilialDados.query.order_by(FilialDados.sincronizado_em.desc()).first()
        return reg.sincronizado_em if reg else None

    @staticmethod
    def listar_filiais_cache():
        """Lista as filiais do cache local (``filiais_dados``).

        Mesmo formato de :meth:`listar_filiais_oracle`, porém SEM consultar
        o Oracle. Usado como fallback da tela /configuracao/filiais quando o
        ERP está indisponível — sem isso a tela ficava inutilizável (sem
        lista e sem como alterar a seleção).
        """
        registros = FilialDados.query.order_by(FilialDados.codfilial).all()
        return [
            {
                'codigo': str(reg.codfilial or '').strip(),
                'razaosocial': str(reg.razao_social or '').strip(),
                'cgc': str(reg.cnpj or '').strip(),
                'endereco': str(reg.endereco or '').strip(),
                'uf': str(reg.uf or '').strip().upper(),
                'cidade': str(reg.cidade or '').strip(),
                'codmunicipio': str(reg.codmunicipio or '').strip(),
                'cep': str(reg.cep or '').strip(),
            }
            for reg in registros
        ]

    # ------------------------------------------------------------------
    # Persistência da seleção (SQLite local)
    # ------------------------------------------------------------------
    @staticmethod
    def get_filiais_salvas() -> list:
        """Retorna SOMENTE a seleção salva (sem fallback do config.toml).

        Lista vazia significa "nenhuma seleção salva" (nunca salva ou
        salva sem nenhuma filial marcada) — o chamador decide se aplica o
        fallback de ``Config.FILIAIS``. A tela /configuracao/filiais usa
        isso para distinguir "seleção salva" de "padrão do config.toml".
        """
        valor = ConfiguracaoSistema.get_valor(CHAVE_FILIAIS)
        if not valor:
            return []
        return [c.strip() for c in str(valor).split(',') if c.strip()]

    @staticmethod
    def filiais_do_erp() -> list:
        """Todas as filiais conhecidas do ERP, em ordem de código.

        O cache local (``filiais_dados``) vem primeiro: é barato, é o mesmo
        dado que o XML usa e continua valendo com o Oracle fora do ar. O Oracle
        só é consultado quando o cache está vazio (instalação nova, antes da
        primeira sincronização).

        Lista vazia significa "não há como enumerar filiais agora" — quem
        chama falha com mensagem clara, em vez de chutar uma filial.
        """
        codigos = [
            f['codigo']
            for f in FiliaisService.listar_filiais_cache()
            if f['codigo']
        ]
        if codigos:
            return codigos
        return [
            f['codigo']
            for f in FiliaisService.listar_filiais_oracle(com_dados_extras=False)
            if f['codigo']
        ]

    @staticmethod
    def get_filiais_ativas() -> list:
        """Códigos das filiais que a integração deve processar.

        Precedência:

        1. seleção salva em ``/configuracao/filiais``;
        2. ``Config.FILIAIS`` (``[filiais] codigos`` do config.toml);
        3. **os dois vazios = TODAS as filiais do ERP** (decisão do usuário
           em 23/11/2026).

        O item 3 substituiu o antigo palpite ``['1']``: uma instalação sem
        seleção e sem config.toml processava só a filial 1 sem avisar.
        """
        codigos = FiliaisService.get_filiais_salvas()
        if codigos:
            return codigos
        if Config.FILIAIS:
            return list(Config.FILIAIS)
        return FiliaisService.filiais_do_erp()

    @staticmethod
    def set_filiais_ativas(codigos: list) -> None:
        """Persiste a seleção de filiais ativas na tabela local.

        Valida entrada: aceita apenas códigos numéricos únicos.
        """
        codigos_validos = []
        for codigo in codigos or []:
            codigo = str(codigo).strip()
            if codigo.isdigit() and codigo not in codigos_validos:
                codigos_validos.append(codigo)

        ConfiguracaoSistema.set_valor(
            CHAVE_FILIAIS,
            ','.join(codigos_validos),
            descricao='Filiais ativas usadas na integração GNRE (códigos separados por vírgula)'
        )