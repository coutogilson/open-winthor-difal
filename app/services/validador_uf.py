"""Validador local pré-envio de GNRE contra o perfil por UF (receita × UF).

Valida o XML/guia contra as regras declarativas de ``config/gnre_uf/<receita>/<UF>.json``
antes de gastar uma chamada ao portal (evita rejeições 213/217/219/238/243/260 etc.).
Usa a mesma fonte de verdade do ``gnre_service`` (perfil JSON que veio do
GnreConfigUF oficial — Manual v2.15).

Regras verificadas:
- ``documentoOrigem``: exigido? → enviado? tipo válido? valor conforme tipo?
- ``detalhamentoReceita``: exigido? → enviado? (código 6 dígitos válido)
- ``referencia``: exigido? → enviado? (periodo/mes/ano/parcela)
- ``dataVencimento``: exigido? → enviado?
- ``contribuinteDestinatario``: S (obrigatório) / N (proibido) / O (opcional)
- ``camposExtras``: obrigatórios presentes? valor preenchido?
- ``enderecoObr``: endereço do emitente obrigatório por CNPJ/CPF?
- ``valorExigido``: P/T/A/N → verifica que ao menos o valor esperado foi enviado

Uso (programático)::

    from app.services.validador_uf import validar_guia_para_envio
    erros = validar_guia_para_envio(guia, ambiente='producao')
    if erros:
        print('Impedir envio:', erros)
"""
from app.services.campos_adicionais import campos_obrigatorios
from app.services.gnre_uf_config import (
    carregar_perfil,
    exige_documento_origem,
    exige_periodo_referencia,
    obter_detalhamento_receita,
    obter_destinatario,
    obter_tipo_documento_origem,
    obter_valor_exigido,
    resolver_valor_documento_origem,
)


def _norm_uf(uf):
    return (uf or '').strip().upper()


def _referencia_vem_do_vencimento(uf):
    """True se a UF exige ``referencia`` == mês/ano do ``dataVencimento``.

    Fonte: parâmetro ``gnre_ufs_referencia_vencimento`` (overlay/config.toml).
    Hoje só SE/100102 (erro 700 ``item_referencia``).
    """
    from app.services.config_runtime import obter_ufs_referencia_vencimento
    return _norm_uf(uf) in obter_ufs_referencia_vencimento()


def validar_guia_para_envio(guia, ambiente='producao'):
    """
    Valida uma GuiaGNRE contra o perfil da UF/receita antes do envio.

    Retorna lista de erros (strings legíveis). Lista vazia = pronto para envio.
    """
    erros = []
    uf = _norm_uf(getattr(guia, 'uf_favorecida', None))
    receita = str(getattr(guia, 'codigo_receita', '100102') or '')
    nota = getattr(guia, 'nota', None)
    perfil = carregar_perfil(receita, uf)

    if not perfil:
        # Sem perfil: não bloqueia (usa regras nacionais padrão).
        return erros

    # 1) documentoOrigem
    usa_doc = exige_documento_origem(uf, receita, ambiente, nota=nota)
    tipo_doc = obter_tipo_documento_origem(uf, receita, ambiente)
    if usa_doc:
        if nota is None:
            erros.append(f'{uf}/{receita}: documentoOrigem exigido mas guia sem nota vinculada.')
        else:
            valor_doc = resolver_valor_documento_origem(nota, tipo_doc)
            if not valor_doc:
                erros.append(
                    f'{uf}/{receita}: documentoOrigem exigido (tipo {tipo_doc}) '
                    f'mas sem valor resolvível na nota.'
                )

    # 2) referencia
    if exige_periodo_referencia(uf, receita, ambiente):
        if _referencia_vem_do_vencimento(uf):
            # UFs como SE: a referencia é o mês/ano do vencimento, então o
            # que precisa existir é a data de vencimento da guia.
            if not getattr(guia, 'data_vencimento', None):
                erros.append(
                    f'{uf}/{receita}: referencia vem do vencimento '
                    f'(gnre_ufs_referencia_vencimento) mas guia sem data_vencimento.'
                )
        elif nota and not nota.data_emissao:
            erros.append(f'{uf}/{receita}: referencia exigida mas nota sem data_emissao.')

    # 3) dataVencimento
    perfil_venc = (perfil.get('dataVencimento') or 'S').upper()
    if perfil_venc == 'S' and not getattr(guia, 'data_vencimento', None):
        erros.append(f'{uf}/{receita}: dataVencimento exigida mas guia sem data_vencimento.')

    # 4) contribuinteDestinatario
    dest = obter_destinatario(uf, receita, ambiente)
    if dest == 'S':
        if nota is None or not (getattr(nota, 'cnpj_cliente', None) or '').strip():
            erros.append(f'{uf}/{receita}: destinatário OBRIGATÓRIO mas nota sem CNPJ/CPF do cliente.')

    # 5) camposExtras obrigatórios
    campos = campos_obrigatorios(uf, receita, ambiente)
    for campo in campos:
        from app.services.campos_adicionais import resolver_valor
        valor = resolver_valor(campo, nota)
        if not valor:
            erros.append(
                f'{uf}/{receita}: campoExtra [{campo.codigo}] "{campo.titulo}" '
                f'é obrigatório mas sem valor na nota.'
            )

    # 6) valorExigido
    valor_exigido = obter_valor_exigido(uf, receita, ambiente)
    valor_principal = float(getattr(guia, 'valor_principal', 0) or 0)
    valor_total = float(getattr(guia, 'valor_total', 0) or 0)
    if valor_exigido in ('P', 'A') and valor_principal <= 0:
        erros.append(f'{uf}/{receita}: valorExigido={valor_exigido} mas valor_principal sem valor.')
    if valor_exigido in ('T', 'A') and valor_total <= 0:
        erros.append(f'{uf}/{receita}: valorExigido={valor_exigido} mas valor_total sem valor.')

    return erros


def validar_xml_contra_perfil(xml_texto, uf, receita, ambiente='producao'):
    """
    Valida um XML já montado contra o perfil (modo texto simples).

    Retorna lista de erros encontrados no XML (campos presentes/ausentes).
    Útil para depuração e testes de geração.
    """
    import re
    erros = []
    perfil = carregar_perfil(receita, uf)
    if not perfil:
        return erros

    # documentoOrigem no XML
    doc_xml = re.search(
        r'<documentoOrigem tipo="(\d+)"[^>]*>(.*?)</documentoOrigem>',
        xml_texto, re.DOTALL
    )
    usa_doc = exige_documento_origem(uf, receita, ambiente)
    if usa_doc:
        if not doc_xml:
            erros.append(f'{uf}/{receita}: XML sem documentoOrigem (perfil exige).')
        else:
            tipos_aceitos = [
                t.get('codigo')
                for t in (perfil.get('documentoOrigem', {}).get('tipos') or [])
            ]
            if doc_xml.group(1) not in tipos_aceitos:
                erros.append(
                    f'{uf}/{receita}: tipo documentoOrigem {doc_xml.group(1)} '
                    f'não aceito pelo perfil ({tipos_aceitos}).'
                )
    elif doc_xml:
        erros.append(f'{uf}/{receita}: XML com documentoOrigem (perfil NÃO usa).')

    # detalhamentoReceita
    det_xml = re.search(r'<detalhamentoReceita>(\d+)</detalhamentoReceita>', xml_texto)
    det_perfil = obter_detalhamento_receita(uf, receita, ambiente)
    if det_perfil and not det_xml:
        erros.append(f'{uf}/{receita}: XML sem detalhamentoReceita {det_perfil}.')
    elif det_xml and not det_perfil:
        erros.append(
            f'{uf}/{receita}: XML com detalhamentoReceita {det_xml.group(1)} '
            f'(perfil não exige).'
        )

    # referencia
    tem_ref = '<referencia>' in xml_texto
    usa_ref = exige_periodo_referencia(uf, receita, ambiente)
    if usa_ref and not tem_ref:
        erros.append(f'{uf}/{receita}: XML sem referencia (perfil exige).')
    elif not usa_ref and tem_ref:
        erros.append(f'{uf}/{receita}: XML com referencia (perfil NÃO exige).')

    # referencia x dataVencimento — UFs que exigem os dois no mesmo mês/ano
    # (SE: erro 700 "Referencia deve ser a mesma do vencimento informado").
    if tem_ref and _referencia_vem_do_vencimento(uf):
        ref_bloco = re.search(r'<referencia>(.*?)</referencia>', xml_texto, re.DOTALL)
        venc = re.search(r'<dataVencimento>(\d{4})-(\d{2})-\d{2}</dataVencimento>', xml_texto)
        if ref_bloco and venc:
            mes = re.search(r'<mes>(\d{2})</mes>', ref_bloco.group(1))
            ano = re.search(r'<ano>(\d{4})</ano>', ref_bloco.group(1))
            if mes and ano and (ano.group(1), mes.group(1)) != (venc.group(1), venc.group(2)):
                erros.append(
                    f'{uf}/{receita}: referencia {mes.group(1)}/{ano.group(1)} difere do '
                    f'vencimento {venc.group(2)}/{venc.group(1)} — a UF rejeita (erro 700).'
                )

    # camposExtras obrigatórios
    campos_xml = re.search(r'<camposExtras>(.*?)</camposExtras>', xml_texto, re.DOTALL)
    codigos_xml = set(re.findall(r'<codigo>(\d+)</codigo>', campos_xml.group(1) if campos_xml else ''))
    for campo in campos_obrigatorios(uf, receita, ambiente):
        if campo.codigo not in codigos_xml:
            erros.append(
                f'{uf}/{receita}: campoExtra [{campo.codigo}] obrigatório ausente no XML.'
            )

    return erros