"""Assistente do ABU: mostra a lista de itens, faz as perguntas ao titular e executa um por um.

Só funciona com uma pessoa no teclado. A fila do ALADIN não usa este arquivo: lá, quem cria e
autoriza a ordem é o próprio ALADIN. A lista fica em lista.json (modelo no LEIA_ME).
"""
import contextlib
import csv
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import abu
import preparo
from tela import Parar

CORRECOES_DO_ENSAIO = ["descricao", "capa", "musica", "volume", "marcacoes", "horario"]
TROCADO = "arquivo diferente do que foi auditado"
SEM_VERIFICACAO = {"LIMITE_10_DIA_ATINGIDO", "NAO_CONCLUIDA_NO_PRAZO", "ERRO_APOS_RETENTATIVA"}
COLUNAS = ["Data/Hora", "SKU", "Produto", "ID do rascunho", "Texto/hashtags", "Capa", "Marcações", "Verif. música",
           "Verif. conteúdo", "Faixa", "Música dB", "Original dB", "Situação", "Falta conferir", "Rascunhos na conta"]


def pergunta(texto, valido, erro):
    while True:
        resposta = input(texto).strip()
        if valido(resposta):
            return resposta
        print(f"  {erro}")


def sim(texto):
    return pergunta(f"{texto} (S/N) ", lambda r: r.upper() in ("S", "N"), "Responda S ou N").upper() == "S"


def escolha(texto, opcoes):
    return pergunta(texto, lambda r: r in opcoes, f"Digite um destes: {', '.join(opcoes)}")


def chamar(*argumentos):
    """Roda um comando do ABU e devolve (resposta, código), sem encher a tela com o relatório técnico."""
    saida, erros = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True) for _ in "12")
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erros):
        codigo = abu.main(list(argumentos))
    texto, motivo = (s.buffer.getvalue().decode("ascii", "replace") for s in (saida, erros))
    try:
        return json.loads(texto), codigo
    except ValueError:  # as paradas vêm como texto, com os acentos em código
        return {"motivos": [(motivo or texto).strip().encode("ascii", "replace").decode("unicode_escape") or "sem resposta"]}, codigo


def preparar_janela(ligar):
    """Windows: impede o notebook de dormir e o clique na janela preta de congelar o robô."""
    with contextlib.suppress(Exception):
        import ctypes
        nucleo = ctypes.windll.kernel32
        nucleo.SetThreadExecutionState(ctypes.c_uint(0x80000003 if ligar else 0x80000000))
        if ligar:
            nucleo.GetStdHandle.restype = ctypes.c_void_p
            teclado, modo = ctypes.c_void_p(nucleo.GetStdHandle(ctypes.c_uint(0xFFFFFFF6))), ctypes.c_uint()
            if nucleo.GetConsoleMode(teclado, ctypes.byref(modo)):
                nucleo.SetConsoleMode(teclado, ctypes.c_uint(modo.value & ~0x40 | 0x80))


def pendentes(lista, diario, conta):
    """Devolve (itens a fazer, itens que só o titular pode conferir).

    Rascunho já salvo nunca é incluído de novo: se ficou faltando algo, volta como revisão só do que faltou."""
    ultimo, itens, manuais = {}, [], []
    for r in sorted(diario.registros(), key=lambda r: r["historico"][-1]["em"]):
        if r["conta"] == conta and {"RASCUNHO_SALVO", "CONFERIDO_SEM_MUDANCA"} & set(r.get("codigos", [])):
            ultimo[re.sub(r"_\d{8}-\d{6}$", "", r["ordem_id"]).removesuffix("_FALTA")] = r
    for item in lista:
        ordem = item["ordem"]
        if ordem["conta"] != conta:
            continue
        r = ultimo.get(ordem["ordem_id"])
        if not r:
            itens.append(item)
            continue
        codigos = set(r["codigos"])
        falta = set(preparo.CORRECOES) - {"capa"} if "ERRO" in codigos else set()
        if "PENDENTE_MUSICA_HUMANA" in codigos:
            falta |= {"musica", "volume"}
        if SEM_VERIFICACAO & codigos:
            falta |= {"verificacoes"}
        ident = ordem.get("draft_id") or (r.get("relatorio") or {}).get("draft_id")
        if r.get("conclusao_do_titular") or falta and not ident:
            manuais.append(item)
        elif falta and ordem["tipo"] == "REVISAO":  # nunca mexe no que a ordem original não mandou
            falta = falta & {*ordem["correcoes"], "verificacoes"}
            if falta:
                itens.append({**item, "ordem": {**ordem, "correcoes": sorted(falta)}})
        elif falta:
            texto = r["descricao"]
            itens.append({"nome": f"{item['nome']} — completar: {', '.join(sorted(falta))}", "ordem": {
                **ordem, "ordem_id": f"{ordem['ordem_id']}_FALTA", "tipo": "REVISAO", "draft_id": ident,
                "correcoes": sorted(falta), "trecho_atual": [texto], "legenda_aprovada": separar(texto, "texto já salvo pelo ABU"),
                "mp4_sha256": r["mp4_sha256"], "capa_sha256": r["capa_sha256"], "dispensas": r.get("dispensas") or []}})
    return itens, manuais


def separar(texto, aprovado_em):
    """Descrição inteira -> legenda e hashtags, no formato de legenda_aprovada."""
    return {"texto": texto.split("#")[0].strip(), "hashtags": re.findall(r"#\w+", texto), "aprovado_em": aprovado_em}


def destravar(diario, conta):
    """Mostra o que ficou parado e só libera com a confirmação do titular. False: continua parado."""
    for r in diario.registros():
        if r["conta"] == conta and r["fase"] != "FECHAMENTO":
            print(f"\nUma execução foi interrompida: {r['produto']} ({r['slot'][:16].replace('T', ' ')}).")
            if not sim("Você já olhou os Rascunhos no TikTok para saber se esse item foi salvo?"):
                return False
            # A revisão interrompida volta para a lista: repetir é seguro, porque ela só corrige o que estiver diferente.
            existe = r["tipo"] == "INCLUSAO" and sim("O rascunho desse item está lá?")
            diario.concluir(r["ordem_id"], existe, "conferido pelo titular no assistente")
    for tipo in ("INCLUSAO", "REVISAO"):
        trava = diario.motivo_da_trava(conta, tipo)
        if trava:
            print(f"\nO robô parou da última vez: {trava}")
            if not sim("Você já conferiu e quer liberar esta conta para continuar?"):
                return False
            diario.liberar(conta, tipo, "liberado pelo titular no assistente")
    return True


def linha(item):
    quando = datetime.fromisoformat(item["ordem"]["slot"])
    acao = "novo" if item["ordem"]["tipo"] == "INCLUSAO" else "já está nos rascunhos"
    return f"{quando:%d/%m %H:%M}  {item['nome']}  [{acao}]"


def falta_resposta(item):
    return bool(item.get("texto_proposto") or item.get("perguntas") or item.get("parado"))


def confirmar(item):
    """Faz as perguntas próprias do item. Devolve a ordem pronta, ou None se o titular não confirmou."""
    ordem = json.loads(json.dumps(item["ordem"]))
    agora = datetime.now(preparo.BRASILIA).isoformat(timespec="minutes")
    if item.get("texto_proposto"):
        texto = item["texto_proposto"]
        print(f"\n{linha(item)}\n  Motivo da troca do texto: {item['motivo_do_texto']}\n  Texto proposto:\n\n    {texto['texto']}\n\n"
              f"    {' '.join(texto['hashtags'])}\n")
        if not sim("Aprova este texto?"):
            return None
        ordem["legenda_aprovada"] = {**texto, "aprovado_em": agora}
    for questao in item.get("perguntas", []):
        if not sim(f"\n{linha(item)}\n  {questao['texto']}"):
            return None
        if questao.get("campo") == "dispensa_48h":
            ordem["dispensa_48h"] = f"titular, no assistente, {agora}"
        elif questao.get("campo") == "dispensas":
            ordem["dispensas"] = [{"sku": ordem["sku"], "conta": ordem["conta"], "lista": questao["lista"],
                                   "registro": f"titular, no assistente, {agora}"}]
    return ordem


def conferir(ordem, pasta_dados, ensaio=False):
    """Confere a pasta e os arquivos, sem abrir o navegador. Devolve (ordem pronta, relatório, código de saída)."""
    ordem = {**ordem, "ordem_id": f"{ordem['ordem_id']}{'_ENSAIO' if ensaio else ''}_{datetime.now():%Y%m%d-%H%M%S}"}
    if ensaio:  # outro dia e outra hora, para o calendário e a lista de horas também serem testados
        # O texto do ensaio é o que o rascunho já tem ou o da ficha; nada é gravado.
        texto = (ordem.get("trecho_atual") or [""])[0]
        if not texto:
            try:
                ficha = preparo.ler_ficha((Path(ordem["pasta"]) / preparo.FICHA).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, preparo.Recusa) as erro:
                return ordem, {"motivos": [f"Não consegui ler a ficha. O Google Drive está aberto? {erro}"]}, 1
            texto = preparo.montar_descricao(ficha["legenda"], ficha["hashtags"])
        ordem["legenda_aprovada"] = separar(texto, "ensaio, sem gravação")
        slot = datetime.fromisoformat(ordem["slot"]) + timedelta(days=1, hours=1)
        ordem.update(gravar=False, modo="PILOTO", correcoes=CORRECOES_DO_ENSAIO, slot=slot.isoformat())
    arquivo = pasta_dados / "ordens" / f"{ordem['ordem_id']}.json"
    preparo.gravar_json(arquivo, ordem)
    resposta, codigo = chamar("conferir", "--arquivo", str(arquivo))
    if codigo and all(TROCADO in m for m in resposta["motivos"]):
        print("  O vídeo ou a capa mudou depois da auditoria da pasta.")
        if sim("  Os arquivos que estão na pasta agora são os finais, aprovados por você?"):
            pasta = Path(ordem["pasta"])
            ordem.update(mp4_sha256=preparo.sha256(pasta / preparo.VIDEO), capa_sha256=preparo.sha256(pasta / preparo.CAPA))
            preparo.gravar_json(arquivo, ordem)
            resposta, codigo = chamar("conferir", "--arquivo", str(arquivo))
    return ordem, resposta, codigo


def executar(ordem, pasta_dados):
    """Executa um item já conferido. Devolve (relatório, código de saída)."""
    if ordem["gravar"]:
        ordem["modo"] = "LOTE" if abu.provado(pasta_dados / "homologacao.json", ordem["conta"], ordem["tipo"],
                                              ordem.get("correcoes"), abu.pacote_sha256()) else "PILOTO"
    arquivo = pasta_dados / "ordens" / f"{ordem['ordem_id']}.json"
    preparo.gravar_json(arquivo, ordem)
    return chamar("executar", "--arquivo", str(arquivo))


def contar(relatorio, codigo, ensaio):
    """Resumo em linguagem simples. Nunca diz que deu certo sem listar o que falta."""
    if codigo:
        erro = relatorio.get("erro") or {}
        motivos = relatorio.get("motivos") or [f"{erro.get('motivo', 'veja o relatório')} (etapa: {erro.get('etapa', '?')})"]
        print("  PAROU: " + "; ".join(motivos))
        return
    print("  Ensaio terminado, nada foi salvo." if ensaio else f"  Rascunho conferido no TikTok (ID {relatorio.get('draft_id')}).")
    if relatorio["pendencias"]:
        print("  Falta você conferir:")
    for texto in relatorio["pendencias"]:
        print(f"   - {texto}")
    for texto in relatorio["avisos"]:
        print(f"   · aviso: {texto}")


def tabela(relatorio):
    """Uma linha do relatório final, no formato pedido pelo titular."""
    estado = relatorio.get("estado_depois") or relatorio.get("estado_antes") or {}
    musica, verif = relatorio.get("musica") or {}, relatorio.get("verificacoes") or {}
    codigos = relatorio.get("codigos") or [relatorio.get("situacao", "ERRO")]
    data, erro = estado.get("data"), (relatorio.get("erro") or {}).get("motivo")
    certas = estado and all(estado.get(n) == v for n, v in abu.Execucao.marcacoes().items())
    ruim = {"DESCRICAO_DIFERENTE", "ERRO"} & set(codigos)
    return dict(zip(COLUNAS, [
        f"{data[2]:02}/{data[1]:02}/{data[0]} {estado.get('hora')}" if data else "sem data", relatorio.get("sku"),
        relatorio.get("produto"), relatorio.get("draft_id"), "" if not estado else "conferir" if ruim else "OK",
        "presente" if estado.get("capa") else "", "OK" if certas else "conferir" if estado else "",
        (verif.get("verificar_musica") or {}).get("resultado"), (verif.get("verificar_conteudo") or {}).get("resultado"),
        musica.get("titulo") or musica.get("barra"), musica.get("musica_db"), musica.get("original_db"),
        " + ".join(codigos), "; ".join([*relatorio.get("motivos", []), *([erro] if erro else []),
                                        *relatorio.get("pendencias", [])]),
        f"{relatorio.get('contagem_depois', relatorio.get('contagem_antes', '?'))}/50"]))


def gravar_tabela(destino, relatorios):
    destino.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(destino, "w", encoding="utf-8-sig", newline="") as arquivo:
            escritor = csv.DictWriter(arquivo, COLUNAS, delimiter=";")
            escritor.writeheader()
            escritor.writerows(map(tabela, relatorios))
    except PermissionError:  # aberta no Excel: a próxima gravação leva tudo
        print("  A tabela está aberta em outro programa. Feche-a para ela ser atualizada.")


def mostrar_na_tela():
    return sys.stdin.isatty() and sys.stdout.isatty()


def main():
    if not mostrar_na_tela():
        print("PARADO: o assistente precisa de uma pessoa no teclado", file=sys.stderr)
        return 2
    config = json.loads((abu.PASTA / "config.json").read_text(encoding="utf-8"))
    lista = preparo.ler_json(abu.PASTA / "lista.json") or []
    pasta_dados = Path(os.path.expandvars(config["pasta_dados"]))
    try:
        preparo.conferir_disco(pasta_dados.anchor or "/", config["regras"].get("disco_minimo_gib", 10))
    except preparo.Recusa as recusa:
        print(f"PARADO: pouco espaço no disco C: {recusa}. Libere espaço e abra de novo.")
        return 2
    while True:
        try:
            with abu.Trava(pasta_dados / "robo.lock"):  # nenhuma execução presa em outra janela
                unica = abu.Trava(pasta_dados / "assistente.lock").__enter__()
            break
        except Parar:
            input("\nHá OUTRA janela preta do ABU aberta. Feche as outras, deixe só esta e aperte Enter: ")
    preparar_janela(True)
    abu.TITULAR = abu.chamar_titular
    try:
        return conduzir(config, lista, pasta_dados)
    finally:
        abu.TITULAR = None
        preparar_janela(False)
        unica.__exit__()


def conduzir(config, lista, pasta_dados):
    diario = preparo.Diario(pasta_dados)
    contas = list(config["contas"])
    for n, conta in enumerate(contas, 1):
        print(f"{n} = {conta}")
    conta = contas[int(escolha("Qual conta? ", [str(n) for n in range(1, len(contas) + 1)])) - 1]
    if not destravar(diario, conta):
        print("Nada foi feito. Confira no TikTok e abra de novo.")
        return 1
    agora = datetime.now(preparo.BRASILIA)
    itens, manuais = pendentes(lista, diario, conta)
    itens.sort(key=lambda i: i["ordem"]["slot"])
    for i in manuais:
        print(f"  confira você no TikTok, o robô não sabe se ficou completo: {linha(i)}")
    vencidos = [i for i in itens if preparo.hora_de_brasilia(i["ordem"]["slot"]) < agora + timedelta(minutes=25)]
    itens = [i for i in itens if i not in vencidos]
    for i in vencidos:
        print(f"  horário já passou, fora da lista: {linha(i)}")
    if not itens:
        print("Não há itens para o robô fazer nesta conta.")
        return 0
    print("\nAbrindo o TikTok para confirmar a conta...")
    codigo = abu.main(["entrar", "--conta", conta])  # à vista: é aqui que o titular entra na conta ou libera o navegador
    if codigo:
        return codigo

    livres = [i for i in itens if not falta_resposta(i)]
    print(f"\n1 = Fazer UM vídeo\n2 = Fazer os {len(livres)} vídeos 100% aprovados, em ordem de horário\n"
          f"3 = Fazer TODOS os {len(itens)}: antes eu pergunto o que falta em {len(itens) - len(livres)} deles")
    tem_rascunho = any(i["ordem"]["tipo"] == "REVISAO" for i in itens)
    if tem_rascunho:
        print("E = ENSAIO em um rascunho que já existe (nada é salvo)")
    modo = escolha("Escolha: ", ["1", "2", "3", *(["E", "e"] if tem_rascunho else [])]).upper()
    ensaio = modo == "E"
    abertos = livres if modo == "2" else [i for i in itens if not ensaio or i["ordem"]["tipo"] == "REVISAO"]
    if not abertos:
        print("Nenhum vídeo desta conta está 100% aprovado. Use a opção 1 ou 3 para responder o que falta.")
        return 1
    print()
    for n, item in enumerate(abertos, 1):
        print(f"{n:3} = {linha(item)}" + ("  << falta sua resposta" if falta_resposta(item) and not ensaio else "")
              + (f"\n        PARADO: {item['parado']}" if item.get("parado") else ""))
    if modo in ("1", "E"):
        abertos = [abertos[int(escolha("\nQual item? ", [str(n) for n in range(1, len(abertos) + 1)])) - 1]]
    abertos = [i for i in abertos if not i.get("parado")]

    # Todas as perguntas vêm antes; depois o robô segue sozinho.
    if ensaio:
        trabalho = [(i, dict(i["ordem"])) for i in abertos]
    else:
        trabalho = [(i, confirmar(i)) for i in abertos]
        for i, ordem in trabalho:
            if not ordem:
                print(f"  fica de fora: {linha(i)}")
        trabalho = [(i, ordem) for i, ordem in trabalho if ordem]
    if not trabalho:
        print("Nenhum item para fazer.")
        return 1
    print("\nVou fazer:")
    for item, _ in trabalho:
        print(f"  {linha(item)}")
    if not (sim("\nTodos estão liberados para esta conta (Gate 0) e aprovados por você?") and sim("O estoque de todos foi conferido?")):
        print("Itens não confirmados. Nada foi feito.")
        return 1
    aprovacao = {"g0_liberado": True, "estoque_ok": True, "aprovado_por": "titular, no assistente",
                 "aprovado_em": agora.isoformat(timespec="minutes"), "fonte": "resposta no teclado"}
    relatorios, prontos, codigo = [], [], 0
    print("\nConferindo as pastas e os arquivos. Pode demorar se o Drive ainda precisar baixar os vídeos.")
    for item, ordem in trabalho:
        print(f"\n{linha(item)}")
        ordem, relatorio, codigo = conferir({**ordem, "elegibilidade": aprovacao}, pasta_dados, ensaio=ensaio)
        if codigo:
            contar(relatorio, codigo, ensaio)
            relatorios.append({"sku": ordem["sku"], "produto": ordem["produto"], **relatorio})
            if codigo == 2:  # vale para a conta toda (disco, trava): não adianta seguir
                prontos.clear()
                break
        else:
            print("  pronto")
            prontos.append((item, ordem))
    destino = pasta_dados / "relatorios" / f"TABELA_{conta.lstrip('@')}_{agora:%Y%m%d_%H%M%S}.csv"
    if prontos:
        print("\nAgora é com o robô. Deixe o notebook na tomada, com a tampa aberta, e não use a janela do navegador.\n"
              "Se eu precisar de você, esta janela apita e aparece por cima.")
    for n, (item, ordem) in enumerate(prontos, 1):
        print(f"\n[{n}/{len(prontos)}] {linha(item)}")
        relatorio, codigo = executar(ordem, pasta_dados)
        contar(relatorio, codigo, ensaio)
        relatorios.append({"sku": ordem["sku"], "produto": ordem["produto"], **relatorio})
        if not ensaio:
            gravar_tabela(destino, relatorios)  # a cada item, para não se perder se algo interromper
        if codigo == 2:
            print("\nO robô parou esta conta. Nenhum outro item será feito até você conferir.")
            break
        time.sleep(3)
    if not ensaio:
        gravar_tabela(destino, relatorios)
        print(f"\nTabela para abrir no Excel: {destino}")
    print(f"Fotos de cada passo: {pasta_dados / 'evidencias'}")
    fotos = [e for r in relatorios if r.get("erro") for e in r.get("evidencias", []) if Path(e).is_file()]
    if fotos and hasattr(os, "startfile"):
        print("Abri a foto da tela em que ele parou. Mande essa imagem e a desta janela.")
        os.startfile(fotos[-1])
    return codigo


if __name__ == "__main__":
    try:
        codigo_final = main()
    finally:
        abu.desconectar()
    sys.exit(codigo_final)
