"""Serviço de integração com Portal GNRE Nacional."""
import os
import re
import warnings
import requests
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, unescape
from datetime import datetime

from app.services.campos_adicionais import montar_campos_extras_xml
from app.services.config_uf_gnre import (
    exige_documento_origem,
    obter_tipo_documento_origem,
    obter_detalhamento_receita,
)
from app.services.gnre_uf_config import (
    exige_periodo_referencia,
    obter_destinatario,
    resolver_valor_documento_origem,
)
from app.models.configuracao import FilialUF, FilialDados
from app.services.config_runtime import (
    data_vencimento_gnre,
    obter_ufs_referencia_vencimento,
)
from app.services.filiais_service import FiliaisService
from config.config import Config

# Suprimir warnings de certificado não-verificado apenas em HOMOLOGAÇÃO
# (verificar_ssl_homologacao=false). Em PRODUÇÃO a verificação é obrigatória.
if not Config.GNRE_VERIFICAR_SSL_HOMOLOGACAO:
    warnings.filterwarnings(
        'ignore',
        message='.*Unverified HTTPS request.*',
        category=requests.packages.urllib3.exceptions.InsecureRequestWarning
    )

# Namespace GNRE (conforme Manual de Integração - não usar prefixos)
NS_GNRE = "http://www.gnre.pe.gov.br"
ET.register_namespace('', NS_GNRE)

# Quadro III do Manual v2.15 — retornos de falha da UF no resultado do lote.
# Usado só como rótulo de reserva: a UF às vezes devolve o código SEM descrição
# (07/11/2026: motivo 703 com <descricao> vazia na guia 2254/RR).
MOTIVOS_FALHA_UF = {
    '701': 'Erro na validação do retorno da UF',
    '702': 'Guia invalidada pela UF sem motivo',
    '703': 'Falha na comunicação com a UF',
    '704': 'Mensagem de erro da UF',
    '705': 'UF sem endereço de serviço',
    '706': 'Guia invalidada por contingência da UF',
    '707': 'Guia invalidada pela UF — tentando novamente',
    '708': 'UF não retornou XML',
    '709': 'Guia não encontrada',
}


def identificador_guia(guia, nota=None):
    """Identificador enviado ao portal (``identificadorGuia``, ``[0-9]{1,10}``).

    Formato: ``<numnota><guia.id><tentativa>``.

    POR QUE A TENTATIVA (07/11/2026): o portal DEDUPLICA pelo identificador.
    Reenviar a mesma guia com o mesmo identificador devolve o LOTE ANTERIOR
    (recepção "100" com o recibo antigo) em vez de processar de novo — foi o
    que aconteceu com a NF 3424/RR, cujo reenvio devolveu o protocolo
    26000553838047 e o mesmo 403/703. ``guia.tentativas_envio`` é incrementado
    a cada envio (``emitir_gnre_individual``/``emitir_lote_agrupado``), então
    cada tentativa usa um identificador novo e o portal abre um lote novo.

    O prefixo ``numnota`` continua na frente porque dá rastreabilidade na
    consulta do portal (mesma nota em reintegrações); o ``guia.id`` mantém a
    unicidade entre guias da mesma nota (o fluxo de cancelamento não deleta
    guias). Se o conjunto estourar os 10 dígitos do XSD, cai para formatos
    mais curtos, sem nunca devolver vazio quando há id.
    """
    base = ''
    if nota is not None and getattr(nota, 'numnota', None):
        base = str(nota.numnota).strip()
    guia_id = str(getattr(guia, 'id', '') or '').strip()
    tentativa = int(getattr(guia, 'tentativas_envio', 0) or 0)
    # Guia ainda NÃO enviada (tentativas_envio = 0) mantém o formato histórico
    # ``<numnota><id>``: é o que aparece no download do XML antes do envio. A
    # partir da 1ª tentativa real (o envio incrementa o contador ANTES de montar
    # o XML) o sufixo ``1``, ``2``... entra, e cada reenvio abre lote novo.
    sufixo_tentativa = str(tentativa) if tentativa > 0 else ''

    for candidato in (f"{base}{guia_id}{sufixo_tentativa}", f"{guia_id}{sufixo_tentativa}",
                      f"{base}{guia_id}", guia_id):
        if candidato and candidato.isdigit() and len(candidato) <= 10:
            return candidato
    return ''


def formatar_motivos(motivos):
    """Formata ``motivosRejeicao`` em linhas legíveis (código | campo | descrição).

    Quando a UF devolve o motivo SEM descrição (ex.: 703 em 07/11/2026), usa o
    texto do Quadro III do Manual v2.15 para a linha não sair vazia — era o
    caso da guia 2254/RR, cuja mensagem persistida só dizia "Falha na
    comunicação com a UF".
    """
    linhas = []
    for motivo in motivos or []:
        codigo = str(motivo.get('codigo') or '').strip()
        campo = str(motivo.get('campo') or '').strip()
        descricao = str(motivo.get('descricao') or '').strip()
        if not (codigo or campo or descricao):
            continue
        rotulo = MOTIVOS_FALHA_UF.get(codigo)
        partes = []
        if codigo:
            # Só usa o rótulo do Manual quando a UF não mandou descrição própria.
            partes.append(
                f"Código: {codigo} ({rotulo})" if rotulo and not descricao
                else f"Código: {codigo}"
            )
        if campo:
            partes.append(f"Campo: {campo}")
        if descricao:
            partes.append(f"Descrição: {descricao}")
        linhas.append(' | '.join(partes))
    return linhas


def _texto_xml(valor):
    """Converte o XML (bytes/str) para texto persistível no banco."""
    if isinstance(valor, (bytes, bytearray)):
        return valor.decode('utf-8', errors='replace')
    return str(valor) if valor is not None else None


class GNREService:
    """
    Serviço de integração com Portal GNRE Nacional
    Baseado em: https://www.gnre.pe.gov.br:444/gnre/portal/automacao.jsp
    """

    def __init__(self, ambiente=None):
        self.ambiente = ambiente or Config.GNRE_AMBIENTE

        if self.ambiente == 'producao':
            self.base_url = Config.GNRE_PRODUCAO_URL
            self.url_qrcode = "https://www.gnre.pe.gov.br/gnre/consultas/qrcode.jsp"
        else:
            self.base_url = Config.GNRE_HOMOLOGACAO_URL
            self.url_qrcode = "https://www.testegnre.pe.gov.br/gnre/consultas/qrcode.jsp"

        self.endpoints = {
            'lote_recepcao': f"{self.base_url}/GnreLoteRecepcao",
            # Endpoint real do portal (WSDL: GnreResultadoLote?wsdl → HTTP 200).
            # "GnreLoteResultado" retorna 404 (não existe no portal).
            'lote_resultado': f"{self.base_url}/GnreResultadoLote",
            # Serviços de consulta em lote de consultas de GNRE (Manual v2.15).
            # Usados futuramente para consulta de guias por lote (GnreLoteRecepcaoConsulta
            # + GnreResultadoLoteConsulta). Limites oficiais: 50 guias/lote,
            # 100 itens/guia, 300 itens/lote.
            'lote_recepcao_consulta': f"{self.base_url}/GnreLoteRecepcaoConsulta",
            'lote_resultado_consulta': f"{self.base_url}/GnreResultadoLoteConsulta",
            'consulta_gnre': f"{self.base_url}/GnreConsulta",
            # ATENÇÃO (Manual v2.15 + página de automação): o nome REAL do serviço
            # é "GnreConfigUF" (com "UF" maiúsculo). A grafia "GnreConfigUf"
            # (último "f" minúsculo) retorna NoService em ambos os canais.
            'consulta_config': f"{self.base_url}/GnreConfigUF"
        }

        # Configurar certificado digital
        self.cert_path = Config.GNRE_CERTIFICADO_PATH
        self.cert_senha = Config.GNRE_CERTIFICADO_SENHA
        self.cnpj_emitente = Config.GNRE_CNPJ
        self.ie_emitente = Config.GNRE_IE

        # Chave privada separada (opcional - usada se certificado em PEM)
        self.cert_key = os.getenv('CERTIFICADO_KEY')
        # Controle de verificação SSL do webservice
        self.verify_ssl = True
        if self.ambiente == 'producao':
            self.verify_ssl = True
        else:
            self.verify_ssl = bool(Config.GNRE_VERIFICAR_SSL_HOMOLOGACAO)

    def gerar_xml_lote(self, guias):
        """
        Gera XML de Lote de GNRE no formato TLote_GNRE (versão 2.00).

        Conforme Manual de Integração v2.11 e lote_gnre_v2.00.xsd:
        - Namespace: http://www.gnre.pe.gov.br (sem prefixos)
        - Estrutura: TLote_GNRE -> guias -> TDadosGNRE
        - TDadosGNRE v2.00: ufFavorecida, tipoGnre, contribuinteEmitente,
          itensGNRE/item (receita, documentoOrigem, referencia, dataVencimento,
          valor), valorGNRE, dataPagamento, identificadorGuia.

        ATENÇÃO (configuração por UF — Manual v2.15): o tipo/valor do
        ``documentoOrigem``, o ``detalhamentoReceita``, a ``referencia``, o
        ``contribuinteDestinatario`` e os ``camposExtras`` são resolvidos pelo
        perfil declarativo (``config/gnre_uf/<receita>/<UF>.json`` — origem
        ``GnreConfigUF`` de produção). Cada UF/receita tem regras próprias,
        ex. (coletado do portal em 10/08/2026):
        - RJ/100102 → tipo 24 (CHAVE DO DFe) + campo 117 "Data de Emissão";
        - PR/100102 → tipo 10 (NOTA FISCAL = numnota) + campo 107 chave NFe/CTe;
        - MT/100102 → tipo 22 (CHAVE DA NFe) + ``detalhamentoReceita`` 000055;
        - SE/100102 → tipo 10 + campo 77 chave NFe/CTe;
        - MS/PB → NÃO usam documentoOrigem (campo 88/99 chave obrigatório).
        """
        guias_xml = []
        # UFs cuja referência (mês/ano) deve ser a do VENCIMENTO, não a da nota
        # (SEFAZ-SE — erro 700 ``item_referencia``). Lido uma vez por lote:
        # o overlay/config.toml pode mudar em runtime (tela de parâmetros).
        ufs_ref_vencimento = set(obter_ufs_referencia_vencimento())
        for guia in guias:
            # Determinar lista de notas: multi-documentos ou simples
            if getattr(guia, 'is_multi', False):
                notas = guia.notas_vinculadas()
                tipo_gnre = '1'
            else:
                notas = [guia.nota] if guia.nota else []
                tipo_gnre = '0'

            if not notas:
                continue

            # Nota âncora: para guias multi, é a armazenada em guia.nota_id
            # (maior numnota do grupo — ver _criar_guia_multi_documentos). Usar
            # a MESMA âncora que a correlação do retorno (emitir_lote_agrupado)
            # garante identificadorGuia consistente. Para guias simples, é a
            # própria nota.
            nota_ancora = guia.nota if guia.nota is not None else (notas[0] if notas else None)

            # ---- Contribuinte Emitente ----
            # A IE do emitente DEVE ser a IE da filial NA UF favorecida
            # (Manual v2.11, Quadro II, código 202). Se a filial NÃO tem IE
            # cadastrada para essa UF (tabela filiais_uf), envia apenas o
            # CNPJ (Tipo de Identificação = não inscrito na UF).
            #
            # Dados complementares do emitente (razaoSocial, endereco,
            # municipio, uf) vêm do cache local ``filiais_dados`` (populado
            # a partir do Oracle PCFILIAL durante a sincronização).
            cod_filial = None
            if nota_ancora:
                cod_filial = nota_ancora.codfilial
                cnpj_emit = (nota_ancora.cgc_filial or '').strip() or self.cnpj_emitente
                ie_emit = FilialUF.get_ie(nota_ancora.codfilial, guia.uf_favorecida) \
                    or FilialUF.get_ie(nota_ancora.codfilial, (nota_ancora.uf_destino or '').strip().upper())
            else:
                cnpj_emit = self.cnpj_emitente
                ie_emit = None  # Sem nota: não enviar IE (evita rejeição 202)

            # Validação final: cnpj deve ter 14 dígitos MESMO com máscara
            # (ex.: Oracle pode retornar "12.345.678/0001-90"). Remove os
            # não-dígitos antes de validar (evita rejeição 131/133 no XSD).
            if cnpj_emit:
                cnpj_emit = re.sub(r'\D', '', str(cnpj_emit).strip())
                cnpj_emit = cnpj_emit if len(cnpj_emit) == 14 else None

            emitente_id = self._montar_identificacao(
                cnpj=cnpj_emit,
                ie=ie_emit,
                tipo='J'
            )

            # Dados do emitente (cache local filiais_dados ← Oracle PCFILIAL)
            dados_emit = None
            if cod_filial:
                # Prioriza o cache sincronizado; se vazio, tenta cadastro manual
                # em FilialUF (que também pode ter CNPJ preenchido).
                dados_emit = FiliaisService.get_dados_filial(cod_filial)
                if not dados_emit or not (dados_emit.cnpj or '').strip():
                    cnpj_manual = FilialUF.get_cnpj(cod_filial)
                    if cnpj_manual and not (nota_ancora and nota_ancora.cgc_filial):
                        cnpj_emit = cnpj_manual
                        emitente_id = self._montar_identificacao(
                            cnpj=cnpj_emit,
                            ie=ie_emit,
                            tipo='J'
                        )

            emit_razao = ''
            emit_endereco = ''
            emit_municipio = ''
            emit_uf = ''
            if dados_emit:
                emit_razao = self._xml_escape(dados_emit.razao_social or '')[:60]
                emit_endereco = self._xml_escape(dados_emit.endereco or '')[:60]
                emit_uf = self._xml_escape((dados_emit.uf or '').strip().upper())[:2]
                # TCodMunIBGE exige 5 dígitos (sem o código da UF)
                codmun = (dados_emit.codmunicipio or '').strip()
                if codmun.isdigit() and len(codmun) >= 5:
                    emit_municipio = codmun[-5:]
                else:
                    # Fallback: municipio por nome não é aceito pelo XSD (requer código)
                    emit_municipio = ''

            # CEP do emitente (fonte: PCFILIAL.CEP sincronizada para o cache
            # FilialDados — o CEP é DA FILIAL, não do destinatário/nota).
            # O XSD dados_gnre_v2.00.xsd exige exatamente 8 dígitos ([0-9]{8}).
            emit_cep = ''
            if dados_emit:
                emit_cep = ''.join(c for c in (getattr(dados_emit, 'cep', None) or '') if c.isdigit())
                if len(emit_cep) != 8:
                    emit_cep = ''

            # Bloco completo do contribuinteEmitente
            emitente_bloco = f"""<contribuinteEmitente>
                {emitente_id}"""
            if emit_razao:
                emitente_bloco += f"""
                <razaoSocial>{emit_razao}</razaoSocial>"""
            if emit_endereco:
                emitente_bloco += f"""
                <endereco>{emit_endereco}</endereco>"""
            if emit_municipio and len(emit_municipio) == 5 and emit_municipio.isdigit():
                emitente_bloco += f"""
                <municipio>{emit_municipio}</municipio>"""
            if emit_uf:
                emitente_bloco += f"""
                <uf>{emit_uf}</uf>"""
            if emit_cep:
                emitente_bloco += f"""
                <cep>{emit_cep}</cep>"""
            emitente_bloco += """
            </contribuinteEmitente>"""

            # ---- Dados do destinatário (do Winthor) ----
            dest_id = ''
            dest_razao = ''
            dest_municipio = ''
            if nota_ancora:
                dest_tipo = 'J' if (nota_ancora.tipo_pessoa_fj or '').upper() == 'J' else 'F'
                dest_id = self._montar_identificacao(
                    cnpj=nota_ancora.cnpj_cliente if dest_tipo == 'J' else None,
                    cpf=nota_ancora.cnpj_cliente if dest_tipo == 'F' else None,
                    ie=nota_ancora.ie_cliente,
                    tipo=dest_tipo
                )
                dest_razao = self._xml_escape(nota_ancora.cliente or '')
                # TCodMunIBGE exige 5 dígitos (sem o código da UF).
                # O Winthor guarda o código IBGE completo (7 dígitos: UF + município) 
                # ou já com 7 dígitos — usa os 5 últimos quando disponíveis.
                codibge = (nota_ancora.codibge_destino or '').strip()
                if codibge.isdigit() and len(codibge) >= 5:
                    dest_municipio = codibge[-5:]
                else:
                    dest_municipio = ''

            # ---- Referência (período de apuração) ----
            # A base do período é decidida POR UF em _montar_item_xml:
            # - UFs em ``ufs_referencia_vencimento`` (ex.: SE) → mês/ano do
            #   dataVencimento (a UF exige referencia == vencimento);
            # - demais UFs → mês/ano da data de emissão da nota (apuração).
            # Cada <item> tem a sua referência, então o cálculo fica no item.

            # ---- Campos adicionais obrigatórios da UF/receita ----
            # - tipo "D" (data) → ex.: RJ/100102 exige "Data de Emissão"
            #   (código 132 em homologação / 117 em produção — ver campos_adicionais.py).
            # - tipo "T" (chave de acesso) → algumas UFs exigem a chave NFe/CTe
            #   como campo extra em vez de documentoOrigem.
            uf_favorecida = (guia.uf_favorecida or '').strip().upper()
            receita = str(guia.codigo_receita or Config.GNRE_RECEITA_PADRAO)
            ambiente = self.ambiente
            # Base do período de referência desta UF (ver comentário acima)
            ref_por_vencimento = uf_favorecida in ufs_ref_vencimento

            # ---- Configuração por UF (GnreConfigUF — perfil declarativo) ----
            # A configuração oficial de cada UF/receita (config/gnre_uf/<receita>/<UF>.json)
            # substitui os valores globais que causavam as rejeições 217
            # (documentoOrigem), 213 (detalhamentoReceita) e 260 (modelo de chave).
            usa_referencia = exige_periodo_referencia(uf_favorecida, receita, ambiente)
            dest_exigencia = obter_destinatario(uf_favorecida, receita, ambiente)
            detalhamento_receita = obter_detalhamento_receita(uf_favorecida, receita, ambiente)

            # ---- Detalhamento da receita (se a UF/receita exigir) ----
            # Ex.: MT/100102 exige <detalhamentoReceita> — corrige 213.
            detalhamento_xml = ''
            if detalhamento_receita:
                detalhamento_xml = f"""
                <detalhamentoReceita>{detalhamento_receita}</detalhamentoReceita>"""

            # ---- Valores ----
            valor_principal = float(guia.valor_principal or 0)
            valor_fecp = float(getattr(guia, 'valor_fecp', 0) or 0)

            # ---- Data vencimento ----
            dt_venc = ''
            if guia.data_vencimento:
                dt_venc = guia.data_vencimento.strftime('%Y-%m-%d')

            # ---- Data pagamento prevista ----
            dt_pag = datetime.now().strftime('%Y-%m-%d')

            # ---- Valor total da GNRE ----
            valor_gnre = float(guia.valor_total or (valor_principal + valor_fecp))

            # ---- Identificador da guia ----
            # Usa a COMBINAÇÃO `<numnota><guia.id>` como identificador:
            # - numnota na frente: rastreável (mesma nota em reintegrações).
            # - sufixo com o id da guia: garante UNICIDADE no portal. O fluxo
            #   de cancelamento NÃO deleta guias (mantém status CANCELADA),
            #   então o id é monotônico e nunca colide com um identificador
            #   já consumido.
            #
            # MOTIVAÇÃO (13/08/2026): usar APENAS numnota causava reutilização
            # do identificador quando a guia era cancelada e a nota reintegrada —
            # o portal (ex.: BA/100102) devolvia o RECIBO/lote ANTERIOR (mesmo
            # número de recibo + situação 404 "Enviar o lote novamente") em vez
            # de gerar uma guia nova.
            #
            # Limite do XSD: identificadorGuia = [0-9]{1,10}.
            #
            # TENTATIVA (07/11/2026): o identificador agora carrega também o
            # número da tentativa de envio. Sem isso, "Reenviar" é inócuo —
            # o portal deduplica pelo identificador e devolve o lote anterior
            # (ver ``identificador_guia``).
            id_guia = identificador_guia(guia, nota_ancora)
            num_controle = str(getattr(guia, 'numero_controle', '') or '')

            # ---- Montar XML da guia (v2.00) ----
            # A ordem dos elementos segue o XSD dados_gnre_v2.00.xsd:
            # receita -> detalhamentoReceita -> documentoOrigem -> referencia
            itens_xml = []
            for nota in notas:
                item_xml = self._montar_item_xml(
                    guia=guia,
                    nota=nota,
                    uf_favorecida=uf_favorecida,
                    receita=receita,
                    ambiente=ambiente,
                    usa_referencia=usa_referencia,
                    dest_exigencia=dest_exigencia,
                    detalhamento_xml=detalhamento_xml,
                    dt_venc=dt_venc,
                    ref_por_vencimento=ref_por_vencimento
                )
                if item_xml:
                    itens_xml.append(item_xml)

            if not itens_xml:
                continue

            guia_xml = f"""<TDadosGNRE versao="2.00">
                <ufFavorecida>{guia.uf_favorecida}</ufFavorecida>
                <tipoGnre>{tipo_gnre}</tipoGnre>
                {emitente_bloco}
                <itensGNRE>
                    {''.join(itens_xml)}
                </itensGNRE>
                <valorGNRE>{valor_gnre:.2f}</valorGNRE>
                <dataPagamento>{dt_pag}</dataPagamento>
                <identificadorGuia>{id_guia}</identificadorGuia>
            </TDadosGNRE>"""

            guias_xml.append(guia_xml)

        # ---- Montar lote completo ----
        lote_xml = f"""<TLote_GNRE versao="2.00" xmlns="{NS_GNRE}">
            <guias>
                {''.join(guias_xml)}
            </guias>
        </TLote_GNRE>"""

        return lote_xml.encode('utf-8')

    def _montar_item_xml(self, guia, nota, uf_favorecida, receita, ambiente,
                         usa_referencia, dest_exigencia, detalhamento_xml, dt_venc,
                         ref_por_vencimento=False):
        """
        Monta o XML de um <item> da GNRE para uma nota específica.

        Usado tanto para guias simples (1 item) quanto multi-documentos (N itens).
        Cada item tem seu próprio documentoOrigem e camposExtras (chave NFe).

        ``ref_por_vencimento``: quando True (UFs em
        ``gnre_ufs_referencia_vencimento``, ex.: SE), o período de referência é
        o mês/ano do ``dataVencimento`` em vez do mês/ano da nota — a SEFAZ-SE
        exige ``referencia`` igual ao vencimento (erro 700 ``item_referencia``).
        """
        if not nota:
            return ''

        # ---- Configuração por UF para este item ----
        usa_doc_origem = exige_documento_origem(uf_favorecida, receita, ambiente, nota=nota)
        tipo_doc = obter_tipo_documento_origem(uf_favorecida, receita, ambiente)

        # ---- Documento de origem (condicional à UF/receita) ----
        doc_origem_xml = ''
        if usa_doc_origem and tipo_doc:
            valor_doc = resolver_valor_documento_origem(nota, tipo_doc)
            if valor_doc:
                doc_origem_xml = f"""
                <documentoOrigem tipo="{tipo_doc}">{valor_doc}</documentoOrigem>"""

        # ---- Campos adicionais obrigatórios da UF/receita (para esta nota) ----
        campos_extras_xml = montar_campos_extras_xml(
            uf_favorecida,
            receita,
            ambiente=ambiente,
            nota=nota,
        )

        # ---- Valores desta nota ----
        if getattr(guia, 'is_multi', False):
            # Para guias multi-documentos, calcular valor proporcional da nota
            from app.services.fcp_separado import valores_gnre_para_nota
            principal_nota, fecp_nota, _ = valores_gnre_para_nota(nota)
            valor_principal = float(principal_nota or 0)
            valor_fecp = float(fecp_nota or 0)
        else:
            valor_principal = float(guia.valor_principal or 0)
            valor_fecp = float(getattr(guia, 'valor_fecp', 0) or 0)

        # ---- Referência (período de apuração) ----
        # Base por UF: vencimento (ex.: SE — erro 700) ou emissão da nota.
        ref_mes, ref_ano = self._periodo_referencia(
            nota, dt_venc, ref_por_vencimento
        )

        # ---- Dados do destinatário (do Winthor) ----
        dest_id = ''
        dest_razao = ''
        dest_municipio = ''
        if nota:
            dest_tipo = 'J' if (nota.tipo_pessoa_fj or '').upper() == 'J' else 'F'
            dest_id = self._montar_identificacao(
                cnpj=nota.cnpj_cliente if dest_tipo == 'J' else None,
                cpf=nota.cnpj_cliente if dest_tipo == 'F' else None,
                ie=nota.ie_cliente,
                tipo=dest_tipo
            )
            dest_razao = self._xml_escape(nota.cliente or '')
            codibge = (nota.codibge_destino or '').strip()
            if codibge.isdigit() and len(codibge) >= 5:
                dest_municipio = codibge[-5:]
            else:
                dest_municipio = ''

        # ---- Montar XML do item (v2.00) ----
        item_xml = f"""<item>
            <receita>{guia.codigo_receita}</receita>"""
        if detalhamento_xml:
            item_xml += detalhamento_xml
        if doc_origem_xml:
            item_xml += doc_origem_xml
        if usa_referencia:
            # <periodo> fica fixo em 0 (MENSAL) — é o que os perfis oficiais
            # (GnreConfigUF) usam para a receita 100102: SE e demais UFs com
            # exigePeriodoApuracao=N / periodosApuracao vazio não restringem o
            # tipo de período. Só mes/ano variam (ver _periodo_referencia).
            item_xml += f"""
            <referencia>
                <periodo>0</periodo>
                <mes>{ref_mes}</mes>
                <ano>{ref_ano}</ano>
            </referencia>"""
        item_xml += f"""
            <dataVencimento>{dt_venc}</dataVencimento>
            <valor tipo="11">{valor_principal:.2f}</valor>"""
        if valor_fecp > 0:
            item_xml += f"""
            <valor tipo="12">{valor_fecp:.2f}</valor>"""
        if dest_id and dest_exigencia != 'N':
            dest_bloco = f"""
            <contribuinteDestinatario>
                {dest_id}"""
            if dest_razao:
                dest_bloco += f"""
                <razaoSocial>{dest_razao}</razaoSocial>"""
            if dest_municipio and len(dest_municipio) == 5 and dest_municipio.isdigit():
                dest_bloco += f"""
                <municipio>{dest_municipio}</municipio>"""
            dest_bloco += """
            </contribuinteDestinatario>"""
            item_xml += dest_bloco
        if campos_extras_xml:
            item_xml += f"""
            {campos_extras_xml}"""
        item_xml += f"""
        </item>"""

        return item_xml

    @staticmethod
    def _periodo_referencia(nota, dt_venc, ref_por_vencimento=False):
        """Retorna ``(mes, ano)`` do período de referência da guia.

        Duas bases possíveis, escolhidas por UF (parâmetro
        ``gnre_ufs_referencia_vencimento``):

        - ``ref_por_vencimento=True`` → mês/ano do ``dataVencimento``.
          Necessário para a SEFAZ-SE, que devolve o erro 700
          "Referencia deve ser a mesma do vencimento informado"
          (campo ``item_referencia``) quando a referência é o mês de apuração
          da nota e o vencimento já caiu em outro mês (regra vigente desde
          17/09/2026: vencimento = data atual + N).
        - ``ref_por_vencimento=False`` → mês/ano da ``data_emissao`` da nota
          (período de apuração do DIFAL — comportamento histórico).

        ``dt_venc`` aceita ``date``/``datetime`` ou a string ``YYYY-MM-DD``
        usada na montagem do XML. Se a fonte escolhida não estiver
        disponível, cai para a outra (nunca devolve mês sem ano).

        Returns:
            tuple(str, str): mês com 2 dígitos e ano com 4 dígitos (ou
            ``('', '')`` se não houver data alguma).
        """
        if ref_por_vencimento and dt_venc:
            if hasattr(dt_venc, 'year'):
                return f'{dt_venc.month:02d}', str(dt_venc.year)
            texto = str(dt_venc).strip()[:10]
            partes = texto.split('-')
            if len(partes) == 3 and len(partes[0]) == 4 and len(partes[1]) == 2:
                return partes[1], partes[0]

        data_emissao = getattr(nota, 'data_emissao', None)
        if data_emissao:
            return f'{data_emissao.month:02d}', str(data_emissao.year)

        return '', ''

    @staticmethod
    def _montar_identificacao(cnpj=None, cpf=None, ie=None, tipo='J'):
        """Monta bloco <identificacao> do contribuinte (v2.00).

        ATENÇÃO (produção, 10/08/2026): o Oracle pode retornar CPF/CNPJ com
        máscara (ex.: "128.500.927-46"). O XSD exige apenas dígitos
        (CPF=[0-9]{11}, CNPJ=[0-9]{14} — e a partir do Manual v2.15 o CNPJ
        aceita alfanumérico, mas a máscara NUNCA é aceita). Remove todos os
        caracteres não-dígitos antes de inserir no XML; se o resultado não
        tiver o comprimento esperado, o campo é omitido (evita rejeição do XSD).
        """
        def _limpar_documento(valor):
            if valor is None:
                return ''
            return re.sub(r'\D', '', str(valor))

        partes = []
        if cnpj and tipo == 'J':
            cnpj_limpo = _limpar_documento(cnpj)
            # Manual v2.15: CNPJ aceita alfanumérico de 14 posições. Mas aqui
            # o CPFCNPJCLIENTE/CGCFILIAL do Oracle é numérico com máscara —
            # após limpar, deve ter 14 caracteres. Se não tiver, omite.
            if len(cnpj_limpo) == 14:
                partes.append(f"<CNPJ>{cnpj_limpo}</CNPJ>")
        elif cpf and tipo == 'F':
            cpf_limpo = _limpar_documento(cpf)
            if len(cpf_limpo) == 11:
                partes.append(f"<CPF>{cpf_limpo}</CPF>")
        if ie:
            # O XSD exige IE apenas numérica de 2 a 16 dígitos ([0-9]{2,16}).
            # Valores como 'ISENTO'/'NÃO INSCRITO' devem ser omitidos.
            ie_limpo = str(ie).strip()
            if ie_limpo.isdigit() and 2 <= len(ie_limpo) <= 16:
                partes.append(f"<IE>{ie_limpo}</IE>")
        return '<identificacao>' + ''.join(partes) + '</identificacao>'

    @staticmethod
    def _xml_escape(texto):
        """Escape de caracteres especiais XML."""
        if texto is None:
            return ''
        amp = chr(38)
        lt = chr(60)
        gt = chr(62)
        quot = chr(34)
        apos = chr(39)
        return (str(texto)
                .replace(amp, amp + 'amp;')
                .replace(lt, lt + 'lt;')
                .replace(gt, gt + 'gt;')
                .replace(quot, quot + 'quot;')
                .replace(apos, apos + 'apos;'))

    def _obter_certificado(self):
        """
        Retorna tupla (cert_pem, key_pem) para o parâmetro ``cert=`` do requests.

        Usa o ``certificado_service`` para converter o PFX (A1) em PEM
        (certificado + cadeia de intermediárias + chave privada), com cache.
        Se ``CERTIFICADO_KEY`` estiver definido no .env (PEM já convertido),
        usa os caminhos diretos (fallback retrocompatível).
        """
        if self.cert_key:
            return (self.cert_path, self.cert_key)

        from app.services.certificado_service import converter_pfx_para_pem
        cert = converter_pfx_para_pem()
        return (cert['cert_pem'], cert['key_pem'])

    def enviar_lote(self, xml_lote):
        """
        Envia lote de GNREs via web service

        ATENÇÃO: Este método só deve ser chamado com autorização explícita.
        Ambiente padrão: homologação.
        """
        # VALIDAÇÃO XSD ANTES DO ENVIO (evita gastar chamada ao portal com XML inválido)
        from app.services.validacao_xsd import validar_xml_lote
        validacao = validar_xml_lote(xml_lote)
        if not validacao['valido']:
            detalhes = ' | '.join(validacao['erros'][:5])
            raise Exception(
                f'XML do lote inválido contra o XSD (lote_gnre_v2.00.xsd): {detalhes}'
            )

        headers = {
            'Content-Type': 'application/soap+xml; charset=utf-8',
            'SOAPAction': ''
        }

        # Envelope SOAP 1.2 conforme WSDL real do portal (GnreLoteRecepcao.wsdl):
        #
        #   targetNamespace: http://www.gnre.pe.gov.br/webservice/GnreLoteRecepcao
        #   Header:         <gnreCabecMsg><versaoDados>2.00</versaoDados></gnreCabecMsg>
        #   Body:           <gnreDadosMsg>...</gnreDadosMsg>  (mixed=true + xs:any)
        #   SOAPAction:     http://www.gnre.pe.gov.br/webservice/GnreLoteRecepcao/processar
        #
        # ATENÇÃO (validado na prática contra o portal de homologação):
        # - <gnreDadosMsg> é mixed="true" com <xs:any/>: o XML do lote deve ser
        #   enviado como ELEMENTOS XML FILHOS REAIS, SEM escape.
        #   Enviar escapado (<TLote_GNRE>) causa erro do Axis:
        #     "Reference is not allowed in prolog" (código 104).
        # - Usar nome de operação errado ("gnreLoteRecepcao") causa:
        #     "No such operation 'gnreLoteRecepcao'".
        ns_ws = "http://www.gnre.pe.gov.br/webservice/GnreLoteRecepcao"
        soap_action = "http://www.gnre.pe.gov.br/webservice/GnreLoteRecepcao/processar"
        xml_lote_texto = xml_lote.decode('utf-8')
        soap_envelope = f"""<?xml version="1.0" encoding="UTF-8"?>
        <soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
            <soap12:Header>
                <gnreCabecMsg xmlns="{ns_ws}">
                    <versaoDados>2.00</versaoDados>
                </gnreCabecMsg>
            </soap12:Header>
            <soap12:Body>
                <gnreDadosMsg xmlns="{ns_ws}">{xml_lote_texto}</gnreDadosMsg>
            </soap12:Body>
        </soap12:Envelope>"""

        headers['SOAPAction'] = soap_action

        try:
            # IMPORTANTE: enviar como BYTES (UTF-8), não como str.
            # Se enviado como str, o requests calcula Content-Length sobre
            # len(str) em CARACTERES, mas transmite em UTF-8 (bytes). Quando o
            # XML contém caracteres não-ASCII (ex.: razão social com Ç/Õ), o
            # servidor lê menos bytes do que o esperado e o envelope SOAP é
            # truncado ("soap12:Envelope must be terminated by the matching
            # end-tag").
            response = requests.post(
                self.endpoints['lote_recepcao'],
                data=soap_envelope.encode('utf-8'),
                headers=headers,
                cert=self._obter_certificado(),
                verify=self.verify_ssl,
                timeout=120
            )

            if response.status_code == 200:
                resultado = self.processar_resposta_lote(response.content)
                if resultado is not None:
                    # Retorno bruto preservado (auditoria/diagnóstico)
                    resultado['_xml_retorno'] = _texto_xml(response.content)
                return resultado
            else:
                raise Exception(f"Erro HTTP {response.status_code}: {response.text}")

        except requests.exceptions.RequestException as e:
            raise Exception(f"Erro na requisição: {str(e)}")

    @staticmethod
    def _local_find(root, nome_local):
        """
        Busca o primeiro elemento por nome local (ignora namespace).

        O XML da GNRE usa o namespace ``http://www.gnre.pe.gov.br``; o
        ElementTree converte tags para ``{namespace}nome``, o que quebra
        ``find('.//situacaoRecepcao')``. Este helper itera a árvore e compara
        apenas a parte final da tag.
        """
        for elem in root.iter():
            tag = elem.tag.split('}')[-1]
            if tag == nome_local:
                return elem
        return None

    @staticmethod
    def _local_findtext(root, nome_local):
        """Retorna o texto do primeiro elemento com o nome local informado."""
        elem = GNREService._local_find(root, nome_local)
        return elem.text if elem is not None else None

    @staticmethod
    def _local_findall(root, nome_local):
        """Retorna todos os elementos com o nome local informado (iteração manual)."""
        resultado = []
        for elem in root.iter():
            tag = elem.tag.split('}')[-1]
            if tag == nome_local:
                resultado.append(elem)
        return resultado

    @staticmethod
    def _extrair_retorno_soap(envelope):
        """
        Extrai o conteúdo do XML de retorno (TretLote_GNRE / TresultLote_GNRE)
        de um envelope SOAP.

        Os WSDLs reais do portal definem os elementos:
        - ``processarResponse`` (GnreLoteRecepcao)
        - ``gnreRespostaMsg``  (GnreResultadoLote)
        - ``gnreRetornoMsg``   (Manual v2.11 §3.4.1)

        Todos são ``mixed=true`` com ``<xs:any/>``. O conteúdo pode vir de duas
        formas:
        - STRING com o XML escapado (texto) → desescapar e retornar bytes;
        - Elementos XML filhos reais (xs:any) → serializar o primeiro filho.

        Retorna: bytes do XML interno, ou None se nenhum retorno foi localizado.
        """
        root = ET.fromstring(envelope)
        for elem in root.iter():
            tag = elem.tag.split('}')[-1]  # sem namespace
            if tag in ('processarResponse', 'gnreRespostaMsg', 'gnreRetornoMsg'):
                # 1) Conteúdo como string escapada (texto)
                if elem.text and elem.text.strip():
                    return unescape(elem.text.strip()).encode('utf-8')
                # 2) Conteúdo como elementos XML filhos reais (xs:any)
                for filho in elem:
                    bytes_filho = ET.tostring(filho, encoding='utf-8', method='xml')
                    return bytes_filho
                # 3) Elemento vazio — continua buscando
        return None

    def processar_resposta_lote(self, xml_resposta):
        """
        Processa XML de resposta do envio do lote (TretLote_GNRE).

        Conforme Manual v2.11 §4.1.2: a resposta da recepção (assíncrona)
        contém ``situacaoRecepcao`` (código 100 = sucesso) e ``recibo/numero``.
        """
        xml_interno = self._extrair_retorno_soap(xml_resposta)
        if xml_interno is None:
            return {
                'codigo': None,
                'descricao': None,
                'recibo': None,
                'data_hora_recibo': None,
                'tempo_estimado': None,
                'sucesso': False,
            }

        root = ET.fromstring(xml_interno)

        resultado = {
            'codigo': None,
            'descricao': None,
            'recibo': None,
            'data_hora_recibo': None,
            'tempo_estimado': None,
            'sucesso': False,
        }

        # Extrair situação da recepção (busca por nome local — ignora namespace)
        sit_recepcao = self._local_find(root, 'situacaoRecepcao')
        if sit_recepcao is not None:
            resultado['codigo'] = self._local_findtext(sit_recepcao, 'codigo')
            resultado['descricao'] = self._local_findtext(sit_recepcao, 'descricao')
            # Código 100 = "Lote recebido com Sucesso" (ou "já foi enviado/processado")
            resultado['sucesso'] = resultado['codigo'] == '100'

        # Extrair recibo
        recibo_elem = self._local_find(root, 'recibo')
        if recibo_elem is not None:
            resultado['recibo'] = self._local_findtext(recibo_elem, 'numero')
            resultado['data_hora_recibo'] = self._local_findtext(recibo_elem, 'dataHoraRecibo')
            resultado['tempo_estimado'] = self._local_findtext(recibo_elem, 'tempoEstimadoProc')

        return resultado

    def processar_resultado_lote(self, xml_resposta):
        """
        Processa XML de resultado do processamento (TresultLote_GNRE).

        Conforme Manual v2.11 §4.2.2: ``situacaoProcess`` (402 = processado
        com sucesso) e, por guia, ``situacaoGuia`` (0 = sucesso),
        ``codigoBarras``, ``linhaDigitavel``, ``qrcodePayload`` e
        ``motivosRejeicao/motivo``.

        Melhoria (reconsulta de protocolo): o retorno agora também inclui
        ``numeroRecibo`` e ``dataHoraRecibo`` quando presentes, permitindo
        persistir a data/hora de recepção informada pelo portal e exibir no
        modal "Recibo / Protocolo GNRE".
        """
        xml_interno = self._extrair_retorno_soap(xml_resposta)
        if xml_interno is None:
            return {
                'situacao': None,
                'descricao': None,
                'numero_recibo': None,
                'data_hora_recibo': None,
                'guias': [],
            }

        root = ET.fromstring(xml_interno)

        resultado = {
            'situacao': None,
            'descricao': None,
            'numero_recibo': None,
            'data_hora_recibo': None,
            'guias': [],
        }

        # Número do recibo / data/hora da recepção (TresultLote_GNRE §4.2.2)
        resultado['numero_recibo'] = self._local_findtext(root, 'numeroRecibo')
        resultado['data_hora_recibo'] = self._local_findtext(root, 'dataHoraRecibo')

        # Extrair situação do processamento do lote (nome local — ignora namespace)
        sit_process = self._local_find(root, 'situacaoProcess')
        if sit_process is not None:
            resultado['situacao'] = self._local_findtext(sit_process, 'codigo')
            resultado['descricao'] = self._local_findtext(sit_process, 'descricao')

        # Extrair cada guia do lote
        for guia_elem in self._local_findall(root, 'guia'):
            guia_result = {
                'situacao_guia': self._local_findtext(guia_elem, 'situacaoGuia'),
                'codigo_barras': self._local_findtext(guia_elem, 'codigoBarras'),
                'linha_digitavel': self._local_findtext(guia_elem, 'linhaDigitavel'),
                'representacao_numerica': self._local_findtext(guia_elem, 'representacaoNumerica'),
                'qrcode_payload': self._local_findtext(guia_elem, 'qrcodePayload'),
                'motivos': [],
                # identificadorGuia (dados_gnre_v2.00.xsd, minOccurs=0): o portal
                # pode devolver o identificador enviado no lote — usado para
                # correlacionar o resultado com a guia local no envio AGRUPADO
                # (várias guias por lote).
                'identificador_guia': self._local_findtext(guia_elem, 'identificadorGuia'),
                # A UF favorecida pode recalcular o vencimento ("Data de
                # Vencimento recalculada pela UF favorecida!") e o valor
                # (mínimo de pagamento do TO, R$ 3,00): o retorno traz os
                # dados EFETIVOS da guia, que valem sobre os enviados.
                'data_vencimento': self._local_findtext(guia_elem, 'dataVencimento'),
                'valor_gnre': self._local_findtext(guia_elem, 'valorGNRE'),
            }
            for motivo in self._local_findall(guia_elem, 'motivo'):
                guia_result['motivos'].append({
                    'codigo': self._local_findtext(motivo, 'codigo'),
                    'descricao': self._local_findtext(motivo, 'descricao'),
                    'campo': self._local_findtext(motivo, 'campo'),
                })
            resultado['guias'].append(guia_result)

        return resultado

    # ==================================================================
    # Vencimento no momento do envio (regra: data atual + N dias)
    # ==================================================================
    def _atualizar_vencimento_para_envio(self, guias):
        """Recalcula o vencimento das guias ANTES do envio ao portal.

        A guia pode ter sido criada dias antes do envio real (reserva
        ABAIXO_MINIMO aguardando consolidação, guia com ERRO esperando
        reenvio, lote agrupado). A regra vigente é
        ``vencimento = data atual + gnre_dias_vencimento``
        (``app/services/config_runtime.py``), então a data é recalculada no
        momento do envio — XML, tela e PCLANC passam a usar a MESMA data.

        Guias já emitidas (com código de barras) NÃO são tocadas: o vencimento
        faz parte do código de barras/linha digitável já gerados no portal.

        Não abre transação nem commit próprio — apenas marca o atributo; a
        persistência aproveita o commit que o chamador já faz após o envio.

        Returns:
            list de guias efetivamente alteradas (para log).
        """
        alteradas = []
        for guia in guias or []:
            if guia is None or getattr(guia, 'codigo_barras', None):
                continue
            if (getattr(guia, 'status', '') or '').upper() in ('EMITIDA', 'PAGA'):
                continue
            novo = data_vencimento_gnre()
            if getattr(guia, 'data_vencimento', None) != novo:
                guia.data_vencimento = novo
                alteradas.append(guia)
        return alteradas

    def emitir_gnre_individual(self, guia, autorizar_envio=False):
        """
        Emite uma GNRE individual (fluxo assíncrono conforme Manual v2.11).

        Fluxo:
        1. Gera o XML do lote com a guia;
        2. Valida contra o XSD (dentro de ``enviar_lote``);
        3. Envia para ``GnreLoteRecepcao`` → resposta com RECIBO
           (código 100 = “Lote recebido com Sucesso”);
        4. Aguarda 30 segundos (tempo mínimo recomendado pelo Manual);
        5. Consulta ``GnreResultadoLote`` com o recibo → situação da guia
           (0 = processada com sucesso) com código de barras / linha digitável.

        Melhorias (reconsulta de protocolo):
        - O retorno do recibo (``dataHoraRecibo``/``tempoEstimadoProc``) é
          propagado no resultado;
        - Quando o lote ainda está em processamento (guia ``situacaoGuia=4``),
          NÃO é marcado como erro — retorna ``situacao='EM_PROCESSAMENTO'``
          para que o chamador mantenha a guia apta à reconsulta;
        - Quando há falha de comunicação com a UF (guia ``situacaoGuia=3`` /
          motivo 703 no Quadro III), a mensagem deixa claro que o recibo foi
          salvo para reconsulta;
        - Quando o retorno não traz guias, a mensagem usa a SITUAÇÃO REAL do
          lote (código + descrição) em vez de "código None".

        ATENÇÃO (SEGURANÇA): Por padrão (autorizar_envio=False) NÃO envia
        nada ao webservice. Em HOMOLOGAÇÃO o sistema pode chamar com
        autorizar_envio=True (controlado por Config.GNRE_AUTORIZAR_ENVIO_*).
        """
        if not autorizar_envio:
            return {
                'sucesso': False,
                'erro': (
                    'Envio ao webservice GNRE não autorizado. '
                    'Para emitir em homologação, chame com autorizar_envio=True '
                    'e apenas após confirmação explícita.'
                )
            }

        try:
            # 0) Vencimento = data atual + N dias, recalculado no envio
            #    (a guia pode ter sido criada dias antes — reserva ABAIXO_MINIMO,
            #    guia com ERRO aguardando reenvio).
            self._atualizar_vencimento_para_envio([guia])

            # 0.1) Conta a tentativa ANTES de montar o XML: ela entra no
            #      identificadorGuia e é o que faz o portal abrir LOTE NOVO em
            #      cada reenvio (07/11/2026 — sem isso o portal devolvia o lote
            #      anterior e o reenvio não tinha efeito nenhum).
            guia.tentativas_envio = (getattr(guia, 'tentativas_envio', 0) or 0) + 1

            # 1) Gerar XML do lote com a guia
            xml_lote = self.gerar_xml_lote([guia])
            # Guarda o lote enviado (auditoria/diagnóstico — antes ficava vazio)
            guia.xml_envio = _texto_xml(xml_lote)

            # 2-3) Enviar lote → resposta com recibo
            resultado = self.enviar_lote(xml_lote)
            if resultado:
                # Retorno bruto do portal (é a única fonte do motivo real de
                # uma falha de UF — ex.: 703 sem descrição na guia 2254/RR)
                guia.xml_retorno = resultado.pop('_xml_retorno', None)

            if not resultado:
                return {'sucesso': False, 'erro': 'Resposta do webservice vazia'}

            # Verificar se o lote foi recebido com sucesso (código 100)
            if not resultado.get('sucesso'):
                return {
                    'sucesso': False,
                    'erro': (
                        f"Lote rejeitado na recepção: código {resultado.get('codigo')} "
                        f"- {resultado.get('descricao')}"
                    )
                }

            recibo = resultado.get('recibo')
            if not recibo:
                return {'sucesso': False, 'erro': 'Resposta do webservice sem número de recibo'}

            # Dados do recibo (data/hora recepção + tempo estimado retornados
            # pelo portal) — propagados para persistência no GuiaGNRE.
            data_hora_recibo = resultado.get('data_hora_recibo')
            tempo_estimado = resultado.get('tempo_estimado')

            # 4) Aguardar tempo mínimo recomendado pelo Manual (30s)
            import time
            time.sleep(30)

            # 5) Consultar resultado do processamento
            resultado_processamento = self.consultar_resultado_lote(recibo)
            if not resultado_processamento:
                return {
                    'sucesso': False,
                    'erro': (
                        'Não foi possível consultar o resultado do lote (recibo '
                        + recibo + '). O recibo foi salvo para reconsulta manual '
                        'ou automática.'
                    ),
                    'recibo': recibo,
                    'data_hora_recibo': data_hora_recibo,
                    'tempo_estimado': tempo_estimado,
                    'situacao_lote_codigo': None,
                    'situacao_lote_descricao': None,
                }

            # Situação do lote (para exibição no modal "Recibo / Protocolo GNRE")
            sit_lote_cod = resultado_processamento.get('situacao')
            sit_lote_desc = resultado_processamento.get('descricao')
            numero_recibo_ret = resultado_processamento.get('numero_recibo') or recibo
            data_hora_recibo_ret = resultado_processamento.get('data_hora_recibo') or data_hora_recibo

            # Base comum do retorno (para persistência no GuiaGNRE)
            retorno_base = {
                'recibo': numero_recibo_ret,
                'data_hora_recibo': data_hora_recibo_ret,
                'tempo_estimado': tempo_estimado,
                'situacao_lote_codigo': sit_lote_cod,
                'situacao_lote_descricao': sit_lote_desc,
            }

            # Extrair a guia (pode haver várias; assumimos a primeira do lote)
            guias_result = resultado_processamento.get('guias') or []
            if not guias_result:
                # Lote ainda em PROCESSAMENTO (400/401): NÃO é erro definitivo —
                # o recibo fica salvo e a reconsulta (manual/automática) retoma.
                # O portal pode levar HORAS para processar um lote (observado
                # 25/08/2026: lotes 401 liberados com código de barras horas
                # depois) — marcar ERRO aqui congelava a guia indevidamente.
                processando = sit_lote_cod in ('400', '401')
                retorno = dict(retorno_base, **{
                    'sucesso': False,
                    'erro': (
                        f"Lote processado sem retorno de guia "
                        f"(código {sit_lote_cod or '—'} - {sit_lote_desc or 'sem descrição'}). "
                        f"Protocolo {numero_recibo_ret} salvo para reconsulta."
                    ),
                    'situacao_guia': None,
                })
                if processando:
                    retorno['situacao'] = 'EM_PROCESSAMENTO'
                return retorno

            guia_result = guias_result[0]
            situacao = guia_result.get('situacao_guia')

            if situacao == '0':
                return dict(retorno_base, **{
                    'sucesso': True,
                    'codigo_barras': guia_result.get('codigo_barras'),
                    'linha_digitavel': guia_result.get('linha_digitavel'),
                    'qrcode_payload': guia_result.get('qrcode_payload'),
                    'data_vencimento': guia_result.get('data_vencimento'),
                    'valor_gnre': guia_result.get('valor_gnre'),
                    'erro': None
                })

            # Situação 4 = "Aguardando processamento" → NÃO é erro definitivo.
            # O recibo fica salvo para reconsulta (manual ou automática).
            if situacao == '4':
                return dict(retorno_base, **{
                    'sucesso': False,
                    'situacao': 'EM_PROCESSAMENTO',
                    'erro': (
                        f"Lote recebido com sucesso (protocolo {numero_recibo_ret}), "
                        f"mas a guia ainda está AGUARDANDO PROCESSAMENTO no portal "
                        f"(situação do lote: {sit_lote_cod or '—'} - {sit_lote_desc or ''}). "
                        f"O protocolo foi salvo — reconsulte em alguns minutos."
                    ),
                    'situacao_guia': situacao,
                })

            # Situação 3 = "Erro de comunicação" (com a UF) → recibo útil p/ reconsulta
            if situacao == '3':
                # Os motivos (Quadro III: 701/703/708...) são a ÚNICA pista do
                # que a UF devolveu. Antes eram descartados aqui e a guia ficava
                # só com "Falha na comunicação com a UF" (07/11/2026, NF 3424/RR
                # — o 703 real só aparecia abrindo o portal).
                motivos = guia_result.get('motivos') or []
                linhas_motivos = formatar_motivos(motivos)
                detalhe = (
                    ' Motivos: ' + ' / '.join(linhas_motivos) + '.'
                    if linhas_motivos else ''
                )
                return dict(retorno_base, **{
                    'sucesso': False,
                    'situacao': 'ERRO_COMUNICACAO',
                    'erro': (
                        f"Falha na comunicação com a UF (protocolo {numero_recibo_ret}). "
                        f"Situação do lote: {sit_lote_cod or '—'} - {sit_lote_desc or ''}."
                        f"{detalhe} O recibo foi salvo — reconsulte; se o erro "
                        f"persistir, reenvie a guia (novo identificador)."
                    ),
                    'motivos': motivos,
                    'situacao_guia': situacao,
                })

            # Rejeitada pelo portal/UF (situações 1/2) ou erro de comunicação
            motivos = guia_result.get('motivos') or []
            # Mensagem detalhada (código | campo | descrição) para persistir
            # no GuiaGNRE.mensagem_erro e exibir no botão "Ver erro" em /notas.
            linhas_motivos = []
            for m in motivos:
                cod = m.get('codigo') or ''
                campo = m.get('campo') or ''
                desc = m.get('descricao') or ''
                if cod or campo or desc:
                    partes = [f"Código: {cod}"] if cod else []
                    if campo:
                        partes.append(f"Campo: {campo}")
                    if desc:
                        partes.append(f"Descrição: {desc}")
                    linhas_motivos.append(' | '.join(partes))
            desc_motivos = '\n'.join(linhas_motivos) or f"Situação da guia: {situacao}"

            return dict(retorno_base, **{
                'sucesso': False,
                'erro': f"Guia não processada:\n{desc_motivos}",
                'motivos': motivos,
                'situacao_guia': situacao,
            })

        except Exception as e:
            return {'sucesso': False, 'erro': str(e)}

    def emitir_lote_agrupado(self, guias, autorizar_envio=False):
        """
        Envia UM lote agrupado com MÚLTIPLAS guias e consulta o resultado UMA
        única vez (fluxo assíncrono conforme Manual v2.15 §4.1/§4.2).

        Diferente de ``emitir_gnre_individual`` (1 guia → 1 lote → 1 recibo →
        30s → 1 consulta), aqui N guias vão no MESMO ``TLote_GNRE`` e o portal
        devolve UM recibo para o lote inteiro. Após 30s, UMA consulta
        (GnreResultadoLote) retorna TODAS as guias do lote de uma vez.

        Tempo esperado: ~35s por lote (independente da quantidade de guias).
        Ex.: 50 guias em lotes de 10 → 5 lotes × ~35s ≈ 3 min.

        Correlação do resultado com as guias locais:
        - Quando o portal devolve ``identificadorGuia`` (dados_gnre_v2.00.xsd,
          minOccurs=0), a correlação usa o identificador enviado
          (``<numnota><guia.id>`` limpo de máscara).
        - Quando o portal NÃO devolve (comportamento observado na BA em
          13/08/2026), usa a ORDEM posicional do retorno (o portal retorna as
          guias na mesma ordem do envio).

        Args:
            guias: lista de GuiaGNRE para enviar no mesmo lote.
            autorizar_envio: guard de segurança (False bloqueia o envio).

        Returns:
            list de dicts — um por guia, com a mesma estrutura de retorno do
            ``emitir_gnre_individual`` (sucesso, codigo_barras, recibo,
            situacao_lote_*, mensagem_erro etc).
        """
        if not autorizar_envio:
            return [{
                'sucesso': False,
                'erro': (
                    'Envio ao webservice GNRE não autorizado. '
                    'Para emitir, chame com autorizar_envio=True e apenas '
                    'após confirmação explícita.'
                ),
                'guia_id': guia.id,
            } for guia in guias]

        try:
            # 0) Vencimento = data atual + N dias para TODAS as guias do lote
            self._atualizar_vencimento_para_envio(guias)

            # 0.1) Tentativa de envio de cada guia (entra no identificadorGuia —
            #      é o que faz o portal abrir lote novo em cada reenvio)
            for guia in guias:
                guia.tentativas_envio = (getattr(guia, 'tentativas_envio', 0) or 0) + 1

            # 1) Gerar XML do lote com TODAS as guias
            xml_lote = self.gerar_xml_lote(guias)
            texto_lote = _texto_xml(xml_lote)
            for guia in guias:
                guia.xml_envio = texto_lote

            # 2-3) Enviar lote → resposta com UM recibo para o lote inteiro
            resultado = self.enviar_lote(xml_lote)
            if resultado:
                retorno_bruto = resultado.pop('_xml_retorno', None)
                for guia in guias:
                    guia.xml_retorno = retorno_bruto

            if not resultado:
                return [{
                    'sucesso': False,
                    'guia_id': guia.id,
                    'erro': 'Resposta do webservice vazia',
                } for guia in guias]

            # Verificar se o lote foi recebido com sucesso (código 100)
            if not resultado.get('sucesso'):
                msg = (
                    f"Lote rejeitado na recepção: código {resultado.get('codigo')} "
                    f"- {resultado.get('descricao')}"
                )
                return [{
                    'sucesso': False,
                    'guia_id': guia.id,
                    'erro': msg,
                    'codigo': resultado.get('codigo'),
                    'descricao': resultado.get('descricao'),
                } for guia in guias]

            recibo = resultado.get('recibo')
            if not recibo:
                return [{
                    'sucesso': False,
                    'guia_id': guia.id,
                    'erro': 'Resposta do webservice sem número de recibo',
                } for guia in guias]

            data_hora_recibo = resultado.get('data_hora_recibo')
            tempo_estimado = resultado.get('tempo_estimado')

            # 4) Aguardar tempo mínimo recomendado pelo Manual (30s)
            import time
            time.sleep(30)

            # 5) Consultar resultado do processamento (UMA vez para o lote)
            resultado_processamento = self.consultar_resultado_lote(recibo)

            retorno_base = {
                'recibo': recibo,
                'data_hora_recibo': data_hora_recibo,
                'tempo_estimado': tempo_estimado,
            }

            if not resultado_processamento:
                # Não foi possível consultar — TODAS as guias ficam com o
                # recibo salvo para reconsulta (ERRO/EM_PROCESSAMENTO).
                return [dict(retorno_base, **{
                    'sucesso': False,
                    'guia_id': guia.id,
                    'erro': (
                        'Não foi possível consultar o resultado do lote (recibo '
                        + recibo + '). O recibo foi salvo para reconsulta manual '
                        'ou automática.'
                    ),
                    'situacao_lote_codigo': None,
                    'situacao_lote_descricao': None,
                }) for guia in guias]

            sit_lote_cod = resultado_processamento.get('situacao')
            sit_lote_desc = resultado_processamento.get('descricao')
            numero_recibo_ret = resultado_processamento.get('numero_recibo') or recibo
            data_hora_recibo_ret = resultado_processamento.get('data_hora_recibo') or data_hora_recibo

            retorno_lote = {
                'recibo': numero_recibo_ret,
                'data_hora_recibo': data_hora_recibo_ret,
                'tempo_estimado': tempo_estimado,
                'situacao_lote_codigo': sit_lote_cod,
                'situacao_lote_descricao': sit_lote_desc,
            }

            guias_result = resultado_processamento.get('guias') or []

            # --- Correlação do retorno com as guias locais ---
            # 1) Por identificadorGuia (quando o portal devolve)
            # 2) Por posição (ordem do envio)
            por_result = {}
            if guias_result:
                por_ident = {}
                for gr in guias_result:
                    ident = (gr.get('identificador_guia') or '').strip()
                    if ident:
                        por_ident[ident] = gr
                for guia in guias:
                    nota = guia.nota if guia.nota else None
                    guia_id_target = identificador_guia(guia, nota)

                    if guia_id_target and guia_id_target in por_ident:
                        por_result[guia.id] = por_ident[guia_id_target]
                    elif guia_id_target:
                        # Tentativa sem prefixo (somente id da guia)
                        for ident, gr in por_ident.items():
                            if str(guia.id) == ident:
                                por_result[guia.id] = gr
                                break

            retornos = []
            for idx, guia in enumerate(guias):
                ret_base = dict(retorno_lote)
                ret_base['guia_id'] = guia.id

                # Escolhe o resultado da guia (por correlação ou posição)
                guia_result = None
                if guia.id in por_result:
                    guia_result = por_result[guia.id]
                elif guias_result and idx < len(guias_result):
                    guia_result = guias_result[idx]

                if guia_result is None:
                    # Lote ainda em PROCESSAMENTO (400/401): NÃO é erro
                    # definitivo — recibo mantido para reconsulta (o portal
                    # pode levar HORAS; observado 25/08/2026).
                    ret_base['sucesso'] = False
                    ret_base['erro'] = (
                        f"Lote processado sem retorno da guia "
                        f"(código {sit_lote_cod or '—'} - {sit_lote_desc or 'sem descrição'}). "
                        f"Protocolo {numero_recibo_ret} salvo para reconsulta."
                    )
                    ret_base['situacao_guia'] = None
                    if sit_lote_cod in ('400', '401'):
                        ret_base['situacao'] = 'EM_PROCESSAMENTO'
                    retornos.append(ret_base)
                    continue

                situacao = guia_result.get('situacao_guia')

                if situacao == '0':
                    ret_base['sucesso'] = True
                    ret_base['codigo_barras'] = guia_result.get('codigo_barras')
                    ret_base['linha_digitavel'] = guia_result.get('linha_digitavel')
                    ret_base['qrcode_payload'] = guia_result.get('qrcode_payload')
                    ret_base['data_vencimento'] = guia_result.get('data_vencimento')
                    ret_base['valor_gnre'] = guia_result.get('valor_gnre')
                    ret_base['erro'] = None
                    ret_base['situacao_guia'] = situacao
                    retornos.append(ret_base)
                    continue

                if situacao == '4':
                    ret_base['sucesso'] = False
                    ret_base['situacao'] = 'EM_PROCESSAMENTO'
                    ret_base['erro'] = (
                        f"Lote recebido com sucesso (protocolo {numero_recibo_ret}), "
                        f"mas a guia ainda está AGUARDANDO PROCESSAMENTO no portal "
                        f"(situação do lote: {sit_lote_cod or '—'} - {sit_lote_desc or ''}). "
                        f"O protocolo foi salvo — reconsulte em alguns minutos."
                    )
                    ret_base['situacao_guia'] = situacao
                    retornos.append(ret_base)
                    continue

                if situacao == '3':
                    # Motivos do Quadro III (701/703/708...) preservados na
                    # mensagem — ver comentário do fluxo individual.
                    motivos = guia_result.get('motivos') or []
                    linhas_motivos = formatar_motivos(motivos)
                    detalhe = (
                        ' Motivos: ' + ' / '.join(linhas_motivos) + '.'
                        if linhas_motivos else ''
                    )
                    ret_base['sucesso'] = False
                    ret_base['situacao'] = 'ERRO_COMUNICACAO'
                    ret_base['erro'] = (
                        f"Falha na comunicação com a UF (protocolo {numero_recibo_ret}). "
                        f"Situação do lote: {sit_lote_cod or '—'} - {sit_lote_desc or ''}."
                        f"{detalhe} O recibo foi salvo — reconsulte; se o erro "
                        f"persistir, reenvie a guia (novo identificador)."
                    )
                    ret_base['motivos'] = motivos
                    ret_base['situacao_guia'] = situacao
                    retornos.append(ret_base)
                    continue

                # Situações 1/2 (rejeitadas) com motivos
                motivos = guia_result.get('motivos') or []
                linhas_motivos = []
                for m in motivos:
                    cod = m.get('codigo') or ''
                    campo = m.get('campo') or ''
                    desc = m.get('descricao') or ''
                    if cod or campo or desc:
                        partes = [f"Código: {cod}"] if cod else []
                        if campo:
                            partes.append(f"Campo: {campo}")
                        if desc:
                            partes.append(f"Descrição: {desc}")
                        linhas_motivos.append(' | '.join(partes))
                desc_motivos = '\n'.join(linhas_motivos) or f"Situação da guia: {situacao}"

                ret_base['sucesso'] = False
                ret_base['erro'] = f"Guia não processada:\n{desc_motivos}"
                ret_base['motivos'] = motivos
                ret_base['situacao_guia'] = situacao
                retornos.append(ret_base)

            return retornos

        except Exception as e:
            return [{
                'sucesso': False,
                'guia_id': guia.id,
                'erro': str(e),
            } for guia in guias]

    def consultar_resultado_lote(self, recibo):
        """
        Consulta o resultado do processamento de um lote (GnreResultadoLote).
        Processo: síncrono. Usa SOAP 1.2 Document/Literal conforme WSDL real.

        WSDL: GnreResultadoLote?wsdl
        - targetNamespace: http://www.gnre.pe.gov.br/webservice/GnreResultadoLote
        - Header: gnreCabecMsg/versaoDados
        - Body:   <gnreDadosMsg>…</gnreDadosMsg> (mixed=true, xs:any)
        - Output: <gnreRespostaMsg>…</gnreRespostaMsg>
        - SOAPAction: .../GnreResultadoLote/consultar
        """
        ns_ws = "http://www.gnre.pe.gov.br/webservice/GnreResultadoLote"
        soap_action = "http://www.gnre.pe.gov.br/webservice/GnreResultadoLote/consultar"
        # ATENÇÃO: o XSD lote_gnre_consulta_v1.00.xsd define o elemento raiz como
        # "TConsLote_GNRE" (com C MAIÚSCULO em "Cons"). Enviar "TconsLote_GNRE"
        # (minúsculo) causa o erro "Cannot find the declaration of element".
        # ATENÇÃO (erro 601 corrigido 10/08/2026): o campo <ambiente> estava
        # HARDCODED em "2" (homologação). Quando o lote foi enviado em PRODUÇÃO,
        # a consulta do recibo com ambiente=2 fazia o portal retornar
        # "código 601 - Tipo do ambiente informado na mensagem difere do
        # ambiente do Serviço". Agora o ambiente é derivado de self.ambiente.
        ambiente_consulta = '1' if self.ambiente == 'producao' else '2'
        tcons_xml = f"""<TConsLote_GNRE xmlns="{NS_GNRE}">
            <ambiente>{ambiente_consulta}</ambiente>
            <numeroRecibo>{recibo}</numeroRecibo>
        </TConsLote_GNRE>"""
        # <gnreDadosMsg> é mixed=true + xs:any → enviar SEM escape (elementos filhos reais)
        soap_envelope = f"""<?xml version="1.0" encoding="UTF-8"?>
        <soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
            <soap12:Header>
                <gnreCabecMsg xmlns="{ns_ws}">
                    <versaoDados>2.00</versaoDados>
                </gnreCabecMsg>
            </soap12:Header>
            <soap12:Body>
                <gnreDadosMsg xmlns="{ns_ws}">{tcons_xml}</gnreDadosMsg>
            </soap12:Body>
        </soap12:Envelope>"""

        try:
            response = requests.post(
                self.endpoints['lote_resultado'],
                data=soap_envelope.encode('utf-8'),
                headers={
                    'Content-Type': 'application/soap+xml; charset=utf-8',
                    'SOAPAction': soap_action
                },
                cert=self._obter_certificado(),
                verify=self.verify_ssl,
                timeout=120
            )

            if response.status_code == 200:
                resultado = self.processar_resultado_lote(response.content)
                if resultado is not None:
                    # Retorno bruto preservado (auditoria/diagnóstico)
                    resultado['_xml_retorno'] = _texto_xml(response.content)
                return resultado

            raise Exception(f"Erro HTTP {response.status_code} ao consultar resultado do lote")

        except Exception as e:
            print(f"Erro ao consultar lote: {str(e)}")
            return None

    def consultar_config_uf(self, uf, receita=None):
        """
        Consulta a configuração oficial de uma UF/receita no portal GNRE
        (serviço ``GnreConfigUF``).

        ATENÇÃO (Manual v2.15 + página de automação): o nome real do serviço
        é ``GnreConfigUF`` (com "UF" maiúsculo) — endereço, namespace e
        SOAPAction. A grafia ``GnreConfigUf`` (último "f" minúsculo) retorna
        ``NoService`` em ambos os canais (homologação e produção).

        Conforme Manual v2.15 e XSD ``consulta_config_uf_v1.00.xsd`` /
        ``config_uf_v1.00.xsd``, a resposta (``TConfigUf``) contém por
        receita:
        - ``exigeDocumentoOrigem`` + ``tiposDocumentosOrigem`` (códigos
          aceitos para o atributo ``tipo`` de ``<documentoOrigem>``);
        - ``exigeDetalhamentoReceita`` + ``detalhamentosReceita``
          (códigos de 6 dígitos válidos);
        - ``exigeProduto`` + ``produtos`` (códigos válidos de produto);
        - ``exigeCamposAdicionais`` + ``camposAdicionais`` (codigo, tipo,
          titulo, obrigatorio);
        - ``valorExigido`` (P/T/A/N/PO/TO/AO), ``exigeValorFecp`` (N/S/O),
          ``exigeContribuinteDestinatario`` (S/N/O — v2.14+ aceita "O"),
          ``exigeDataVencimento``, ``exigeDataPagamento``,
          ``exigePeriodoReferencia``, ``exigePeriodoApuracao`` + ``periodosApuracao``,
          ``exigeParcela``, ``exigeConvenio`` (N/S/O), ``tiposGnre``,
          ``aceitaPgPix`` (S/N), ``enderecoObr[emitCpf, emitCnpj]``.

        Args:
            uf: sigla da UF (ex.: 'PR').
            receita: código da receita (ex.: '100102'). Opcional — se
                omitido, o portal retorna todas as receitas da UF.

        Returns:
            dict com a configuração parseada, ou None em caso de erro.
        """
        ns_ws = "http://www.gnre.pe.gov.br/webservice/GnreConfigUF"
        soap_action = "http://www.gnre.pe.gov.br/webservice/GnreConfigUF/consultar"
        ambiente = '2' if self.ambiente != 'producao' else '1'

        receita_xml = ''
        if receita:
            receita_xml = f"<receita>{str(receita).strip()}</receita>"

        tconfig_xml = f"""<TConsultaConfigUf xmlns="{NS_GNRE}">
            <ambiente>{ambiente}</ambiente>
            <uf>{str(uf).strip().upper()}</uf>
            {receita_xml}
        </TConsultaConfigUf>"""
        # gnreDadosMsg é mixed=true + xs:any → enviar SEM escape (elementos filhos reais)
        soap_envelope = f"""<?xml version="1.0" encoding="UTF-8"?>
        <soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
            <soap12:Header>
                <gnreCabecMsg xmlns="{ns_ws}">
                    <versaoDados>2.00</versaoDados>
                </gnreCabecMsg>
            </soap12:Header>
            <soap12:Body>
                <gnreDadosMsg xmlns="{ns_ws}">{tconfig_xml}</gnreDadosMsg>
            </soap12:Body>
        </soap12:Envelope>"""

        try:
            response = requests.post(
                self.endpoints['consulta_config'],
                data=soap_envelope.encode('utf-8'),
                headers={
                    'Content-Type': 'application/soap+xml; charset=utf-8',
                    'SOAPAction': soap_action
                },
                cert=self._obter_certificado(),
                verify=self.verify_ssl,
                timeout=120
            )

            if response.status_code != 200:
                raise Exception(f"Erro HTTP {response.status_code} ao consultar configuração da UF")

            return self._parsear_config_uf(response.content)

        except Exception as e:
            print(f"Erro ao consultar configuração UF {uf}: {str(e)}")
            return None

    @staticmethod
    def _parsear_config_uf(envelope):
        """
        Extrai a configuração da UF do envelope SOAP (TConfigUf).

        O conteúdo pode vir como string escapada ou elementos XML reais
        (mixed=true + xs:any), semelhante aos outros serviços.
        """
        xml_interno = GNREService._extrair_retorno_soap(envelope)
        if xml_interno is None:
            return None

        root = ET.fromstring(xml_interno)

        resultado = {
            'uf': GNREService._local_findtext(root, 'uf'),
            'situacao': None,
            'receitas': [],
        }

        sit_elem = GNREService._local_find(root, 'situacaoConsulta')
        if sit_elem is not None:
            resultado['situacao'] = {
                'codigo': GNREService._local_findtext(sit_elem, 'codigo'),
                'descricao': GNREService._local_findtext(sit_elem, 'descricao'),
            }

        for receita_elem in GNREService._local_findall(root, 'receita'):
            if receita_elem is root:
                continue
            rec = {
                'codigo': receita_elem.get('codigo') or GNREService._local_findtext(receita_elem, 'receita'),
                'descricao': receita_elem.get('descricao') or '',
                'courier': None,
                'exige_contribuinte_emitente': None,
                'exige_documento_origem': None,
                'tipos_documentos_origem': [],
                'versoes_xml_doc_origem': [],
                'exige_detalhamento_receita': None,
                'detalhamentos_receita': [],
                'exige_produto': None,
                'produtos': [],
                'exige_periodo_referencia': None,
                'exige_periodo_apuracao': None,
                'periodos_apuracao': [],
                'exige_parcela': None,
                'exige_campos_adicionais': None,
                'campos_adicionais': [],
                'exige_contribuinte_destinatario': None,
                'exige_data_vencimento': None,
                'exige_data_pagamento': None,
                'exige_convenio': None,
                'exige_valor_fecp': None,
                'valor_exigido': None,
                'tipos_gnre': [],
                'aceita_pg_pix': None,
            }

            # codigo/descricao podem vir como atributos da tag <receita codigo=.. descricao=..>
            if not rec['codigo']:
                rec['codigo'] = GNREService._local_findtext(receita_elem, 'codigo')
            if not rec['descricao']:
                rec['descricao'] = GNREService._local_findtext(receita_elem, 'descricao')

            # courier
            elem = GNREService._local_find(receita_elem, 'courier')
            if elem is not None:
                rec['courier'] = (elem.text or '').strip().upper()

            # exigeContribuinteEmitente
            elem = GNREService._local_find(receita_elem, 'exigeContribuinteEmitente')
            if elem is not None:
                rec['exige_contribuinte_emitente'] = (elem.text or '').strip().upper()

            # exigeDocumentoOrigem
            elem = GNREService._local_find(receita_elem, 'exigeDocumentoOrigem')
            if elem is not None:
                rec['exige_documento_origem'] = (elem.text or '').strip().upper()

            # tiposDocumentosOrigem/tipoDocumentoOrigem
            for tipo_elem in GNREService._local_findall(receita_elem, 'tipoDocumentoOrigem'):
                cod = GNREService._local_findtext(tipo_elem, 'codigo')
                desc = GNREService._local_findtext(tipo_elem, 'descricao')
                if cod:
                    rec['tipos_documentos_origem'].append({
                        'codigo': cod,
                        'descricao': desc or '',
                    })

            # versoesXmlDocOrigem
            for ver_elem in GNREService._local_findall(receita_elem, 'versao'):
                texto = (ver_elem.text or '').strip()
                if texto:
                    rec['versoes_xml_doc_origem'].append(texto)

            # exigeDetalhamentoReceita
            elem = GNREService._local_find(receita_elem, 'exigeDetalhamentoReceita')
            if elem is not None:
                rec['exige_detalhamento_receita'] = (elem.text or '').strip().upper()

            # detalhamentosReceita/detalhamentoReceita
            for det_elem in GNREService._local_findall(receita_elem, 'detalhamentoReceita'):
                cod = GNREService._local_findtext(det_elem, 'codigo')
                desc = GNREService._local_findtext(det_elem, 'descricao')
                if cod:
                    rec['detalhamentos_receita'].append({
                        'codigo': cod,
                        'descricao': desc or '',
                    })

            # exigeProduto / produtos
            elem = GNREService._local_find(receita_elem, 'exigeProduto')
            if elem is not None:
                rec['exige_produto'] = (elem.text or '').strip().upper()
            for prod_elem in GNREService._local_findall(receita_elem, 'produto'):
                cod = GNREService._local_findtext(prod_elem, 'codigo')
                desc = GNREService._local_findtext(prod_elem, 'descricao')
                if cod:
                    rec['produtos'].append({'codigo': cod, 'descricao': desc or ''})

            # exigePeriodoReferencia / exigePeriodoApuracao / periodosApuracao
            elem = GNREService._local_find(receita_elem, 'exigePeriodoReferencia')
            if elem is not None:
                rec['exige_periodo_referencia'] = (elem.text or '').strip().upper()
            elem = GNREService._local_find(receita_elem, 'exigePeriodoApuracao')
            if elem is not None:
                rec['exige_periodo_apuracao'] = (elem.text or '').strip().upper()
            for per_elem in GNREService._local_findall(receita_elem, 'periodoApuracao'):
                cod = GNREService._local_findtext(per_elem, 'codigo')
                desc = GNREService._local_findtext(per_elem, 'descricao')
                if cod:
                    rec['periodos_apuracao'].append({'codigo': cod, 'descricao': desc or ''})

            # exigeParcela
            elem = GNREService._local_find(receita_elem, 'exigeParcela')
            if elem is not None:
                rec['exige_parcela'] = (elem.text or '').strip().upper()

            # exigeCamposAdicionais
            elem = GNREService._local_find(receita_elem, 'exigeCamposAdicionais')
            if elem is not None:
                rec['exige_campos_adicionais'] = (elem.text or '').strip().upper()

            # camposAdicionais/campoAdicional
            for campo_elem in GNREService._local_findall(receita_elem, 'campoAdicional'):
                cod = GNREService._local_findtext(campo_elem, 'codigo')
                titulo = GNREService._local_findtext(campo_elem, 'titulo')
                tipo = GNREService._local_findtext(campo_elem, 'tipo')
                obrig = GNREService._local_findtext(campo_elem, 'obrigatorio')
                if cod:
                    rec['campos_adicionais'].append({
                        'codigo': cod,
                        'titulo': titulo or '',
                        'tipo': (tipo or 'T').upper(),
                        'obrigatorio': (obrig or 'N').upper(),
                    })

            # exigeContribuinteDestinatario
            elem = GNREService._local_find(receita_elem, 'exigeContribuinteDestinatario')
            if elem is not None:
                rec['exige_contribuinte_destinatario'] = (elem.text or '').strip().upper()

            # exigeDataVencimento / exigeDataPagamento / exigeConvenio
            elem = GNREService._local_find(receita_elem, 'exigeDataVencimento')
            if elem is not None:
                rec['exige_data_vencimento'] = (elem.text or '').strip().upper()
            elem = GNREService._local_find(receita_elem, 'exigeDataPagamento')
            if elem is not None:
                rec['exige_data_pagamento'] = (elem.text or '').strip().upper()
            elem = GNREService._local_find(receita_elem, 'exigeConvenio')
            if elem is not None:
                rec['exige_convenio'] = (elem.text or '').strip().upper()

            # exigeValorFecp
            elem = GNREService._local_find(receita_elem, 'exigeValorFecp')
            if elem is not None:
                rec['exige_valor_fecp'] = (elem.text or '').strip().upper()

            # valorExigido
            elem = GNREService._local_find(receita_elem, 'valorExigido')
            if elem is not None:
                rec['valor_exigido'] = (elem.text or '').strip().upper()

            # tiposGnre/tipoGnre
            for tg_elem in GNREService._local_findall(receita_elem, 'tipoGnre'):
                texto = (tg_elem.text or '').strip()
                if texto:
                    rec['tipos_gnre'].append(texto)

            # aceitaPgPix (v2.15+)
            elem = GNREService._local_find(receita_elem, 'aceitaPgPix')
            if elem is not None:
                rec['aceita_pg_pix'] = (elem.text or '').strip().upper()

            resultado['receitas'].append(rec)

        # enderecoObr (nível TConfigUf — Manual v2.14+)
        # Indica se o endereço do emitente é obrigatório quando identificado
        # por CNPJ ou CPF.
        endereco_obr = GNREService._local_find(root, 'enderecoObr')
        if endereco_obr is not None:
            resultado['endereco_obr'] = {
                'emit_cnpj': GNREService._local_findtext(endereco_obr, 'emitCnpj') or '',
                'emit_cpf': GNREService._local_findtext(endereco_obr, 'emitCpf') or '',
            }

        return resultado

    def consultar_gnre_por_barras(self, codigo_barras):
        """
        Consulta uma GNRE específica pelo código de barras
        """
        gnre_consulta_xml = f"""<gnreConsulta xmlns="{NS_GNRE}">
            <codigoBarras>{codigo_barras}</codigoBarras>
        </gnreConsulta>"""
        # gnreDadosMsg é mixed=true + xs:any → enviar SEM escape (elementos filhos reais)
        soap_envelope = f"""<?xml version="1.0" encoding="UTF-8"?>
        <soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
            <soap12:Body>
                <gnreConsulta xmlns="{NS_GNRE}">
                    <gnreDadosMsg>{gnre_consulta_xml}</gnreDadosMsg>
                </gnreConsulta>
            </soap12:Body>
        </soap12:Envelope>"""

        response = requests.post(
            self.endpoints['consulta_gnre'],
            data=soap_envelope.encode('utf-8'),
            headers={'Content-Type': 'application/soap+xml; charset=utf-8'},
            cert=self._obter_certificado(),
            verify=self.verify_ssl,
            timeout=30
        )

        return response.content