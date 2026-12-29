"""Assistente do teste acompanhado: faz as perguntas ao titular, monta a ordem e chama o ABU.

Só funciona com uma pessoa no teclado. A fila do ALADIN não usa este arquivo: lá, quem cria e
autoriza a ordem é o próprio ALADIN.
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import abu
import preparo

CORRECOES_DO_ENSAIO = ["descricao", "capa", "musica", "volume", "marcacoes", "horario"]


def pergunta(texto, valido, erro):
    while True:
        resposta = input(texto).strip().strip('"')
        if valido(resposta):
            return resposta
        print(f"  {erro}")


def sim(texto):
    return pergunta(f"{texto} (S/N) ", lambda r: r.upper() in ("S", "N"), "Responda S ou N").upper() == "S"


def quando(texto):
    try:
        return datetime.strptime(texto, "%d/%m/%Y %H:%M")
    except ValueError:
        return None


def montar(agora):
    """Devolve a ordem, ou None se o titular não confirmou a elegibilidade."""
    ensaio = pergunta("\n1 = Ensaiar em um rascunho que já existe (nada é salvo)\n2 = Incluir um rascunho novo (salva como "
                      "rascunho)\nEscolha: ", lambda r: r in ("1", "2"), "Digite 1 ou 2") == "1"
    pasta = Path(pergunta("Pasta do slot (copie o caminho e cole aqui): ",
                          lambda r: (Path(r) / preparo.FICHA).is_file(), f"Não achei {preparo.FICHA} nessa pasta"))
    ficha = preparo.ler_ficha((pasta / preparo.FICHA).read_text(encoding="utf-8"))
    na_pasta = re.search(r"SKU[_ -]*(\d{1,4})(?!\d)", pasta.name, re.I)
    ordem = {
        "ordem_id": f"TESTE-{agora:%Y%m%d-%H%M%S}", "tipo": "REVISAO" if ensaio else "INCLUSAO", "modo": "PILOTO",
        "gravar": not ensaio, "conta": ficha["conta"], "produto": ficha["produto"], "pasta": str(pasta),
        "sku": ficha["sku"] or (na_pasta.group(1) if na_pasta else ""),
        "versao": ficha["versao"] or preparo.versao_normal(pasta.name) or ""}
    print(f"\n  Conta: {ordem['conta']}\n  Produto: {ordem['produto']}\n  SKU: {ordem['sku']} {ordem['versao']}\n")
    ordem["slot"] = quando(pergunta("Data e hora do slot (exemplo 03/01/2027 18:00): ", quando,
                                    "Use dia/mês/ano hora:minuto")).isoformat()
    if ensaio:
        ordem["draft_id"] = pergunta("ID do rascunho (o número no endereço, com ele aberto): ",
                                     lambda r: re.fullmatch(r"\d{10,20}", r), "O ID tem só números")
        ordem["correcoes"] = CORRECOES_DO_ENSAIO
        trecho = input("Se o texto do rascunho for diferente do da ficha, cole o começo dele (senão, Enter): ").strip()
        ordem.update({"trecho_atual": trecho} if trecho else {})
    if not (sim("Este item está liberado para esta conta (Gate 0)?") and sim("O estoque foi conferido?")):
        return None
    ordem["elegibilidade"] = {"g0_liberado": True, "estoque_ok": True, "aprovado_por": "titular, no teste acompanhado",
                              "aprovado_em": agora.isoformat(timespec="minutes"), "fonte": "resposta no teclado"}
    return ordem


def main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("PARADO: o assistente precisa de uma pessoa no teclado", file=sys.stderr)
        return 2
    try:
        ordem = montar(datetime.now(preparo.BRASILIA))
    except (preparo.Recusa, UnicodeDecodeError) as erro:
        print(f"Ficha com problema: {erro}")
        return 1
    if not ordem:
        print("Item não confirmado. Nada foi feito.")
        return 1
    config = json.loads((abu.PASTA / "config.json").read_text(encoding="utf-8"))
    arquivo = Path(os.path.expandvars(config["pasta_dados"])) / "ordens" / f"{ordem['ordem_id']}.json"
    preparo.gravar_json(arquivo, ordem)
    print("\n=== Conferência dos arquivos ===")
    if abu.main(["conferir", "--arquivo", str(arquivo)]):
        print("\nO item não passou na conferência. Nada foi feito no TikTok.")
        return 1
    if not sim("\nO texto acima está certo? Abrir o navegador agora?"):
        return 1
    saida = abu.main(["executar", "--arquivo", str(arquivo)])
    print("\nTudo certo. Confira o rascunho no TikTok." if not saida else
          "\nO robô parou. Envie o texto acima e as imagens da pasta 'evidencias'.")
    return saida


if __name__ == "__main__":
    sys.exit(main())
