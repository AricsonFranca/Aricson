# ABU — robô de inclusão de rascunhos do TikTok Studio Web

Monta o rascunho completo a partir da pasta oficial do slot. Roda localmente, sem IA.
Nunca publica, agenda, vincula produto ou autoriza anúncio.

**Situação:** em construção, ainda não instalar.

- Pronto: a conferência do item antes de abrir o navegador (`conferir`).
- Falta: envio do vídeo, capa, Descrição, formulário, verificações e música pela aba Favoritos.
- O comando `executar` atual só inclui música, ainda pela aba Recente, e será substituído.

## Conferência do item

    python abu.py conferir --arquivo ordem.json [--arquivo-sha256 ...] [--pacote-sha256 ...]

Lê a ordem (modelo em `ordem.exemplo.json`), a ficha, o vídeo, a capa e a auditoria da pasta. Não grava nada.
Mostra `PRONTO` com o texto exato da Descrição, ou o motivo da recusa.

- `versao` mostra o código do pacote (programa e configuração). Mudou algo, muda o código.
- Bloqueios, hashtags vigentes e frases vedadas ficam em `regras`, no `config.json`.
- A dispensa de um bloqueio vai na ordem, em `dispensas`: `sku`, `conta`, `lista` (o motivo da lista) e `registro`.
- Depois de uma parada, só o titular libera, após conferir a tela:

      python abu.py liberar --conta "@sua_conta" --tipo INCLUSAO --motivo "..."
      python abu.py liberar --ordem-id ABU-0001 --existe sim --motivo "..."

## Comandos atuais de música

    pip install playwright
    copy config.exemplo.json config.json   (preencha contas, faixas e pausados)
    python abu.py entrar   --conta "@sua_conta"
    python abu.py executar --conta "@sua_conta" --rascunho "trecho do texto" [--gravar]
    python abu.py executar --conta "@sua_conta" --todos --gravar --limite 5

- Sem `--gravar`, apenas simula: cancela, reabre o rascunho e confirma que nada mudou.
- A faixa é escolhida pelo ID e só com o filtro Uso comercial ativo, pois há faixas com o mesmo nome.
- O lote exige um rascunho já validado na conta e para no primeiro erro.
- `ordem` está desativado até o orquestrador fornecer a autorização e o registro.
- `mapear` registra a estrutura da tela, se o TikTok mudar.
- Saída: 0 = concluído, 1 = falha em rascunho, 2 = não pôde começar.

Nunca envie ao Git o `config.json`, os `.bat` nem as pastas `perfis` (contém o login) e `mapa`.

Testes: `python testes/test_preparo.py` e `python testes/test_abu.py`
(`ROBO_TESTE_CHROMIUM` aponta para outro Chromium, se necessário).
