# ABU — robô de inclusão de rascunhos do TikTok Studio Web

Monta o rascunho completo a partir da pasta oficial do slot, salva, reabre e confere. Roda localmente, sem IA.
Nunca publica, agenda em definitivo, exclui, descarta, vincula produto ou autoriza anúncio.

**Situação:** programado e testado em uma imitação da tela. Falta o teste acompanhado no TikTok Studio real.
Quatro pontos não puderam ser mapeados e serão provados nesse teste: calendário, lista de horas, envio da capa
e a tecla que aplica o volume. Se algum for diferente do previsto, o robô para antes de salvar e guarda a tela.

## O que ele faz

1. Confere a ordem, a ficha, os arquivos, os bloqueios e o espaço em disco.
2. Confirma a conta, conta os rascunhos e procura duplicidade em Rascunhos e Publicações.
3. Envia o vídeo e a capa e escreve a Descrição.
4. Inclui a primeira faixa da aba **Favoritos** que cubra o vídeo, a −40 dB, com o áudio original em 0 dB.
   Sem faixa útil, salva sem música e avisa (`PENDENTE_MUSICA_HUMANA`).
5. Marca divulgação, Conteúdo de marca e IA; deixa Sua marca e 18+ desligados; escolhe data e hora.
   Horário vencido: salva sem data e avisa (`HORARIO_VENCIDO`).
6. Aguarda as duas verificações, clica em **Salvar rascunho**, reabre e compara tudo.

A revisão de um rascunho existente faz só o que estiver em `correcoes`.

## Primeiro uso

    pip install playwright
    copy config.exemplo.json config.json   (preencha contas, pausados e regras)
    python abu.py entrar --conta "@sua_conta"
    python assistente.py

O assistente lê `lista.json`, pergunta a conta e oferece: ensaio em um rascunho que já existe (nada é salvo), um item
ou todos os itens abertos, em ordem de horário. As perguntas vêm antes; depois ele segue sozinho e grava uma tabela
por conta (`relatorios/TABELA_...csv`). Se algo parar a conta, ele explica e só libera com a sua confirmação.

Cada item de `lista.json` tem `nome` e `ordem` (como em `ordem.exemplo.json`, sem `elegibilidade`) e pode ter:

- `texto_proposto` (`texto` e `hashtags`) e `motivo_do_texto`: só valem se o titular aprovar na hora;
- `perguntas`: cada `texto` precisa de um S; `campo` pode registrar `dispensa_48h` ou `dispensas` (com `lista`);
- `parado`: motivo que deixa o item fora.

Produto sem número: `"sku": "SEM_SKU"`. O robô o reconhece pelo nome, desde que ficha, pasta e auditoria não tenham número.

## Comandos

    python abu.py conferir --arquivo ordem.json [--arquivo-sha256 ...] [--pacote-sha256 ...]
    python abu.py executar --arquivo ordem.json [--arquivo-sha256 ...] [--pacote-sha256 ...]
    python abu.py versao
    python abu.py liberar --conta "@sua_conta" --tipo INCLUSAO --motivo "..."
    python abu.py liberar --ordem-id ABU-0001 --existe sim --motivo "..."

- `conferir` não abre o navegador: mostra `PRONTO` com o texto exato da Descrição, ou o motivo da recusa.
- `executar` faz um item por vez. O modelo da ordem está em `ordem.exemplo.json`.
- `modo: LOTE` exige um `PILOTO` gravado no mesmo dia, na mesma conta e com o mesmo pacote.
- `versao` mostra o código do pacote (programa e configuração). Mudou algo, muda o código.
- `liberar` é só do titular, depois de conferir a tela.
- Bloqueios, hashtags vigentes e frases vedadas ficam em `regras`, no `config.json`.
- A dispensa de um bloqueio vai na ordem, em `dispensas`: `sku`, `conta`, `lista` (o motivo da lista) e `registro`.
- Saída: 0 = concluído, 1 = falha neste item, 2 = parar a conta.
- Um relatório com sucesso ainda pode ter `pendencias`: leia-as. Os `codigos` dizem o que falta conferir.
- Relatórios, imagens e travas ficam na `pasta_dados` do `config.json`.

Nunca envie ao Git o `config.json`, as ordens, os `.bat` nem as pastas `perfis` (contém o login) e `evidencias`.

Testes: `python -m unittest`, dentro da pasta `testes`
(`ROBO_TESTE_CHROMIUM` aponta para outro Chromium, se necessário).

## Navegador do titular

Com `"meu_navegador": true` na conta, o ABU liga no Chrome/Edge que você já deixou aberto e conectado, em vez de usar um perfil próprio.
Em `chrome://inspect/#remote-debugging` (ou `edge://inspect/#remote-debugging`), marque a permissão e clique em Permitir quando o navegador perguntar.
O ABU trabalha só na aba que ele abre e a fecha no fim. A permissão, porém, alcança o navegador inteiro: desmarque-a quando terminar.
