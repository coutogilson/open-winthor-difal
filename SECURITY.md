# Política de segurança

## Como reportar uma vulnerabilidade

Não abra issue pública para falhas de segurança. Envie um relato privado ao
mantenedor via **Security → Report a vulnerability** no GitHub do repositório
(ou pelo e-mail de contato do perfil).

Inclua: versão/commit, passos para reproduzir, impacto esperado e, se houver,
a correção sugerida. Uma confirmação de recebimento é enviada em até 7 dias.

**Nunca** anexe em um relato:

- certificado digital (`.pfx`, `.p12`, `.pem`) ou senha do certificado;
- credenciais do Oracle / `.env`;
- chave de acesso de NF-e real ou dados pessoais de clientes;
- dump do banco (`data/*.db`) ou logs com dados de notas.

## Escopo

Interessam especialmente falhas que permitam:

- escrita no Oracle sem o guard de autorização;
- emissão de guia sem passar pelas travas de modo/ambiente;
- acesso a dados de notas, guias ou PCLANC sem autenticação;
- execução remota de código, injeção de SQL ou SSRF pela configuração do webservice;
- vazamento de segredos pelo repositório, logs ou telas.

## O que não é vulnerabilidade

- O sistema emitir guias reais quando o operador libera `autorizar_envio_producao` —
  é o comportamento documentado;
- Não haver autenticação de dois fatores;
- Avisos de dependências desatualizadas sem impacto demonstrável.

## Versões suportadas

Correções de segurança são aplicadas na última versão publicada (branch `main`).
Versões antigas não recebem correções.
