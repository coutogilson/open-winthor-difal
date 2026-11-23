"""Modelos de Configuração do Sistema."""
from app.models.database import db
from datetime import datetime


class ConfiguracaoSistema(db.Model):
    """Tabela de configurações gerais do sistema"""
    __tablename__ = 'configuracoes_sistema'

    id = db.Column(db.Integer, primary_key=True)
    chave = db.Column(db.String(100), unique=True, nullable=False)
    valor = db.Column(db.String(500))
    descricao = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    @classmethod
    def get_valor(cls, chave, default=None):
        config = cls.query.filter_by(chave=chave).first()
        return config.valor if config else default

    @classmethod
    def set_valor(cls, chave, valor, descricao=None):
        config = cls.query.filter_by(chave=chave).first()
        if config:
            config.valor = valor
            if descricao:
                config.descricao = descricao
        else:
            config = cls(chave=chave, valor=valor, descricao=descricao)
            db.session.add(config)
        db.session.commit()
        return config

    @classmethod
    def remover_valor(cls, chave):
        """Apaga a linha do overlay, e o valor volta a ser o do arquivo.

        Gravar string vazia NÃO é a mesma coisa: vazio é um valor (e passaria a
        sobrescrever o `.env` com nada). Apagar é o que devolve o padrão.
        """
        config = cls.query.filter_by(chave=chave).first()
        if config is None:
            return False
        db.session.delete(config)
        db.session.commit()
        return True


class FornecedorUF(db.Model):
    """
    Mapeamento de Fornecedores por UF para DIFAL
    Cada estado tem seu próprio fornecedor (SEFAZ)
    """
    __tablename__ = 'fornecedores_uf'

    id = db.Column(db.Integer, primary_key=True)
    uf = db.Column(db.String(2), unique=True, nullable=False, index=True)
    codfornec = db.Column(db.Integer, nullable=False)
    fornecedor = db.Column(db.String(200), nullable=False)
    codconta = db.Column(db.String(20), nullable=False)  # Conta contábil padrão
    historico_padrao = db.Column(db.String(200))  # Histórico padrão para lançamento
    ativo = db.Column(db.Boolean, default=True)

    # ------------------------------------------------------------------
    # Conferência do CNPJ da SEFAZ (23/11/2026)
    # ------------------------------------------------------------------
    # ``cnpj_sefaz`` é o CNPJ oficial do favorecido (a SEFAZ da UF), só
    # dígitos — é a referência contra a qual o fornecedor vinculado é
    # conferido no ERP. ``cnpj_vinculado`` é o CNPJ que o fornecedor
    # apontado por ``codfornec`` tem hoje no Winthor (lido na conferência),
    # guardado para a tela mostrar os dois lados da divergência sem
    # consultar o Oracle a cada carregamento. ``cnpj_situacao`` é o
    # resultado da última conferência (OK / VINCULADO / DIVERGENTE /
    # AUSENTE / INVALIDO / SEM_CNPJ) e ``cnpj_verificado_em``, quando ela
    # aconteceu. Ver ``app/services/vinculo_sefaz.py``.
    cnpj_sefaz = db.Column(db.String(14))
    cnpj_vinculado = db.Column(db.String(14))
    cnpj_situacao = db.Column(db.String(20))
    cnpj_verificado_em = db.Column(db.DateTime)
    # Fornecedor que TEM o CNPJ da SEFAZ no ERP, quando o achado é ÚNICO —
    # alvo do botão "Usar este" e o que a tela mostra ao lado da divergência.
    cnpj_codfornec_winthor = db.Column(db.Integer)
    cnpj_fornecedor_winthor = db.Column(db.String(200))

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    @classmethod
    def get_fornecedor_por_uf(cls, uf):
        """Busca fornecedor cadastrado para a UF"""
        return cls.query.filter_by(uf=uf.upper(), ativo=True).first()

    def limpar_conferencia(self):
        """Marca o resultado da conferência como vencido.

        Chamado quando o cadastro muda (CNPJ da SEFAZ ou fornecedor): o
        badge da tela diria "OK" sobre um par que já não é o gravado.
        """
        self.cnpj_vinculado = None
        self.cnpj_situacao = None
        self.cnpj_verificado_em = None
        self.cnpj_codfornec_winthor = None
        self.cnpj_fornecedor_winthor = None

    def pode_usar_fornecedor_winthor(self) -> bool:
        """Há fornecedor do ERP com o CNPJ da SEFAZ e ele não é o vinculado?"""
        return bool(
            self.cnpj_codfornec_winthor
            and self.cnpj_codfornec_winthor != self.codfornec
        )

    def to_dict(self):
        return {
            'id': self.id,
            'uf': self.uf,
            'codfornec': self.codfornec,
            'fornecedor': self.fornecedor,
            'codconta': self.codconta,
            'historico_padrao': self.historico_padrao,
            'ativo': self.ativo,
            'cnpj_sefaz': self.cnpj_sefaz,
            'cnpj_vinculado': self.cnpj_vinculado,
            'cnpj_situacao': self.cnpj_situacao,
            'cnpj_codfornec_winthor': self.cnpj_codfornec_winthor,
            'cnpj_fornecedor_winthor': self.cnpj_fornecedor_winthor,
            'cnpj_verificado_em': (
                self.cnpj_verificado_em.strftime('%d/%m/%Y %H:%M')
                if self.cnpj_verificado_em else None
            ),
        }


class ParametroLancamento(db.Model):
    """
    Parâmetros padrão para lançamentos contábeis
    """
    __tablename__ = 'parametros_lancamento'

    id = db.Column(db.Integer, primary_key=True)

    # Parâmetros do lançamento
    codemp = db.Column(db.Integer, default=1)  # Código do funcionário
    codfilial = db.Column(db.String(10), nullable=False, default='2')

    # Parâmetros fixos do PCLANC
    tiplanc = db.Column(db.String(1), default='C')  # Tipo de lançamento
    tipoparceiro = db.Column(db.String(1), default='F')  # Tipo parceiro
    tipopagto = db.Column(db.String(1), default='C')  # Tipo pagamento

    # Controles
    duplic = db.Column(db.String(1), default='1')
    prest = db.Column(db.String(1), default='N')
    agrupado = db.Column(db.String(1), default='N')
    provparcemp = db.Column(db.String(1), default='N')

    # Moeda
    moeda = db.Column(db.String(1), default='R')
    dvag = db.Column(db.String(1), default='*')

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    @classmethod
    def get_parametros(cls):
        """Retorna parâmetros atuais ou cria padrão"""
        params = cls.query.first()
        if not params:
            params = cls()
            db.session.add(params)
            db.session.commit()
        return params


class FilialDados(db.Model):
    """
    Dados do emitente/filial (PCFILIAL) cacheados localmente.

    Consultados no Oracle (SOMENTE LEITURA) e persistidos aqui para evitar
    uma consulta por guia. Usados no XML GNRE (contribuinteEmitente:
    razaoSocial, endereco, municipio, uf).

    ``codfilial`` é UNIQUE — cada filial tem apenas um registro.
    """
    __tablename__ = 'filiais_dados'
    __table_args__ = (
        db.UniqueConstraint('codfilial', name='uq_filial_dados_codfilial'),
    )

    id = db.Column(db.Integer, primary_key=True)
    codfilial = db.Column(db.String(10), nullable=False, index=True)
    razao_social = db.Column(db.String(100))
    cnpj = db.Column(db.String(14))
    endereco = db.Column(db.String(120))
    uf = db.Column(db.String(2))
    cidade = db.Column(db.String(60))
    codmunicipio = db.Column(db.String(7))  # IBGE 7 dígitos (UF + município)
    cep = db.Column(db.String(8))           # CEP da filial (PCFILIAL.CEP)

    # Controle
    sincronizado_em = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    @classmethod
    def upsert(cls, codfilial, dados: dict):
        """Cria ou atualiza o registro de uma filial."""
        reg = cls.query.filter_by(codfilial=str(codfilial).strip()).first()
        if not reg:
            reg = cls(codfilial=str(codfilial).strip())
            db.session.add(reg)
        reg.razao_social = (dados.get('razao_social') or '')[:100]
        reg.cnpj = (dados.get('cnpj') or '')[:14]
        reg.endereco = (dados.get('endereco') or '')[:120]
        reg.uf = ((dados.get('uf') or '').strip().upper())[:2]
        reg.cidade = (dados.get('cidade') or '')[:60]
        reg.codmunicipio = (dados.get('codmunicipio') or '')[:7]
        reg.cep = (dados.get('cep') or '')[:8]
        reg.sincronizado_em = datetime.utcnow()
        return reg

    @classmethod
    def get_dados(cls, codfilial):
        """Retorna o registro de dados de uma filial (ou None)."""
        if codfilial is None:
            return None
        return cls.query.filter_by(codfilial=str(codfilial).strip()).first()

    def to_dict(self):
        return {
            'codfilial': self.codfilial,
            'razao_social': self.razao_social,
            'cnpj': self.cnpj,
            'endereco': self.endereco,
            'uf': self.uf,
            'cidade': self.cidade,
            'codmunicipio': self.codmunicipio,
            'sincronizado_em': self.sincronizado_em.strftime('%d/%m/%Y %H:%M') if self.sincronizado_em else None,
        }


class FilialUF(db.Model):
    """
    Inscrição Estadual (IE) da filial por UF favorecida.

    Cada filial pode possuir inscrição estadual em uma ou mais UFs.
    - ``(codfilial, uf)`` é ÚNICO: cada filial tem no máximo uma IE por UF.
    - A ausência de registro para ``(codfilial, ufFavorecida)`` indica que
      a filial NÃO é inscrita naquela UF → a GNRE deve enviar apenas o
      CNPJ (Tipo de Identificação), sem a tag ``<IE>`` (Manual v2.11,
      Quadro II, código 202).
    """
    __tablename__ = 'filiais_uf'
    __table_args__ = (
        db.UniqueConstraint('codfilial', 'uf', name='uq_filial_uf'),
    )

    id = db.Column(db.Integer, primary_key=True)
    codfilial = db.Column(db.String(10), nullable=False, index=True)
    uf = db.Column(db.String(2), nullable=False, index=True)
    ie = db.Column(db.String(16), nullable=False)      # IE da filial NA UF
    cnpj = db.Column(db.String(14))                    # CNPJ da filial (opcional, fallback do _str)
    ativo = db.Column(db.Boolean, default=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, onupdate=datetime.utcnow)

    @classmethod
    def get_ie(cls, codfilial, uf):
        """
        Retorna a IE cadastrada da filial na UF, ou None se não inscrita.

        Args:
            codfilial: código da filial (str ou int).
            uf: sigla da UF favorecida (ex.: 'RJ').

        Returns:
            str com a IE (somente dígitos) ou None.
        """
        if codfilial is None or uf is None:
            return None
        reg = cls.query.filter_by(
            codfilial=str(codfilial).strip(),
            uf=str(uf).strip().upper(),
            ativo=True
        ).first()
        if not reg or not reg.ie:
            return None
        ie_limpo = str(reg.ie).strip()
        # XSD TIe: [0-9]{2,16}
        return ie_limpo if (ie_limpo.isdigit() and 2 <= len(ie_limpo) <= 16) else None

    @classmethod
    def get_cnpj(cls, codfilial):
        """Retorna o CNPJ cadastrado da filial (ou None)."""
        if codfilial is None:
            return None
        reg = cls.query.filter_by(
            codfilial=str(codfilial).strip(),
            ativo=True
        ).first()
        if not reg or not reg.cnpj:
            return None
        cnpj_limpo = str(reg.cnpj).strip()
        return cnpj_limpo if (cnpj_limpo.isdigit() and len(cnpj_limpo) == 14) else None

    def to_dict(self):
        return {
            'id': self.id,
            'codfilial': self.codfilial,
            'uf': self.uf,
            'ie': self.ie,
            'cnpj': self.cnpj,
            'ativo': self.ativo,
        }
