# Robô de música para o TikTok Studio Web

Adiciona uma faixa da biblioteca comercial aos rascunhos, no volume configurado. Roda localmente, sem IA.
Nunca publica, agenda, vincula produto ou autoriza anúncio.

**Situação:** seletores calibrados com o mapa da tela de 28/12/2026 e testados em uma imitação local.
Ainda não rodou no TikTok de verdade. Dois pontos só serão confirmados na primeira simulação:
o botão da foto do perfil e o campo de volume da música.

    pip install playwright
    copy config.exemplo.json config.json   (preencha contas, faixas e pausados)
    python robo_musica.py entrar   --conta "@sua_conta"
    python robo_musica.py executar --conta "@sua_conta" --rascunho "trecho do texto" [--gravar]
    python robo_musica.py executar --conta "@sua_conta" --todos --gravar --limite 5
    python robo_musica.py ordem    --conta "@sua_conta" --todos --gravar --limite 5 --autorizado

- Sem `--gravar`, apenas simula: cancela, reabre o rascunho e confirma que nada mudou.
- A faixa é escolhida pelo ID e só com o filtro Uso comercial ativo, pois há faixas com o mesmo nome.
- O lote exige um rascunho já validado na conta e para no primeiro erro.
- `ordem` coloca o trabalho na fila local; `--autorizado` registra a autorização do responsável.
- `mapear` registra a estrutura da tela, se o TikTok mudar.
- Saída: 0 = concluído, 1 = falha em rascunho, 2 = não pôde começar.

Nunca envie ao Git o `config.json`, os `.bat` nem as pastas `perfis` (contém o login) e `mapa`.

Testes: `python testes/test_robo_musica.py`
(`ROBO_TESTE_CHROMIUM` aponta para outro Chromium, se necessário).
