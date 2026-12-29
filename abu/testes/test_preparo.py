"""Testes do preparo: não abrem navegador. Rodar: python3 -m unittest test_preparo"""
import copy
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent))
import abu  # noqa: E402
import preparo as p  # noqa: E402

AGORA = datetime(2027, 1, 3, 9, 0, tzinfo=p.BRASILIA)
FICHA_ANTIGA = """================
FICHA OFICIAL DE PUBLICAÇÃO DO SLOT
================
CONTA TIKTOK: @teste
MODO DE ENTREGA: CALENDARIO_RASCUNHO_OK
PRODUTO: Cola Epóxi 20g
VERSÃO / ÂNGULO: V4 — MASTER
SKU IDENTIFICADOR: 061_V4 — MASTER
--- TEXTO DE PUBLICAÇÃO (LEGENDA DO POST) ---
Cola que resolve pequenos reparos em casa.
--- HASHTAGS OFICIAIS (EXATAMENTE 5) ---
#TikTokShopVerao #Viral #ShopBR #Reparos #Casa
--- ROTEIRO COMPLETO DE LOCUÇÃO ---
Texto falado que nunca vai para a descrição. O link está aqui embaixo.
--- PADRÃO TÉCNICO APLICADO ---
- Publicação TikTok: Trilha CML em -40 dB
================
"""
FICHA_NOVA = """CONTA TIKTOK: @teste\r
DATA / SLOT: Dia 03 — Domingo · SLOT_06_18h00_SKU_061_COLA\r
PRODUTO: Cola Epóxi 20g\r
SKU IDENTIFICADOR: SKU_061\r
\r
--- TEXTO DE PUBLICAÇÃO (LEGENDA DO POST) ---\r
Cola que resolve pequenos reparos em casa.\r
\r
--- HASHTAGS OFICIAIS (EXATAMENTE 5) ---\r
#TikTokShopVerao #Viral #ShopBR #Reparos #Casa\r
\r
--- ROTEIRO COMPLETO DE LOCUÇÃO ---\r
Texto falado.\r
\r
--- PADRÃO TÉCNICO APLICADO ---\r
- Publicação Studio Web (Grade Regular): Trilha CML em -40 dB\r
"""
FICHA_CURTA = """CONTA TIKTOK: @teste
PRODUTO: Cola Epóxi 20g
DATA / SLOT: Dia 03 — Domingo · SLOT_06

--- TEXTO DE PUBLICAÇÃO ---
Cola que resolve pequenos reparos em casa.

--- HASHTAGS OFICIAIS (EXATAMENTE 5) ---
#TikTokShopVerao #Viral #ShopBR #Reparos #Casa

--- ROTEIRO COMPLETO DE LOCUÇÃO ---
Texto falado.

- Studio Web (Grade Regular): Trilha CML em -40 dB
"""
PNG_FIM = b"\0\0\0\0IEND\xaeB`\x82"
DESCRICAO = "Cola que resolve pequenos reparos em casa.\n\n#TikTokShopVerao #Viral #ShopBR #Reparos #Casa"


def mp4(segundos=26.5):
    caixa = lambda tipo, corpo: struct.pack(">I4s", len(corpo) + 8, tipo) + corpo
    mvhd = caixa(b"mvhd", bytes(12) + struct.pack(">II", 1000, int(segundos * 1000)) + bytes(80))
    return caixa(b"ftyp", b"isom0000") + caixa(b"moov", mvhd) + caixa(b"mdat", b"x" * 500)


class Preparo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.pasta = self.raiz / "SLOT_06_18h00_SKU_061_COLA"
        self.pasta.mkdir()
        self.ficha(FICHA_NOVA)
        (self.pasta / p.VIDEO).write_bytes(mp4())
        (self.pasta / p.CAPA).write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 1080, 1920)
                                           + bytes(9) + PNG_FIM)
        self.cfg = json.loads((AQUI.parent / "config.exemplo.json").read_text(encoding="utf-8"))
        self.cfg["contas"] = {"@teste": {}, "@outra": {}}
        self.cfg["regras"]["disco_minimo_gib"] = 0
        self.campanhas = self.cfg["regras"]["hashtags_obrigatorias"]
        self.cfg["regras"]["hashtags_obrigatorias"] = [{"tag": "#TikTokShopVerao"}]
        self.ordem = {
            "ordem_id": "T-1", "tipo": "INCLUSAO", "conta": "@teste", "slot": "2027-01-03T18:00", "sku": "061",
            "produto": "Cola Epóxi 20g", "pasta": str(self.pasta), "modo": "PILOTO", "gravar": True,
            "elegibilidade": {"g0_liberado": True, "estoque_ok": True, "aprovado_por": "titular",
                              "aprovado_em": "2027-01-02", "fonte": "inventário"}}

    def ficha(self, texto):
        (self.pasta / p.FICHA).write_bytes(texto.encode())

    def auditoria(self, **dados):
        (self.pasta / p.AUDITORIA).write_text(json.dumps(dados), encoding="utf-8")

    def preparar(self, **mudancas):
        return p.preparar({**self.ordem, **mudancas}, self.cfg, AGORA)

    def recusa(self, codigo, trecho, **mudancas):
        with self.assertRaises(p.Recusa) as erro:
            self.preparar(**mudancas)
        self.assertEqual(erro.exception.codigo, codigo, erro.exception)
        self.assertIn(trecho, str(erro.exception))

    def test_tres_formatos_de_ficha(self):
        for texto in (FICHA_ANTIGA, FICHA_NOVA, FICHA_CURTA, "\ufeff" + FICHA_NOVA,
                      FICHA_CURTA.replace("TEXTO DE PUBLICAÇÃO", "LEGENDA OFICIAL")):
            self.ficha(texto)
            plano = self.preparar(versao="V4" if texto == FICHA_ANTIGA else None)
            self.assertEqual(plano["descricao"], DESCRICAO)
            self.assertEqual(plano["duracao_s"], 26.5)
            self.assertEqual(plano["programar_para"], "2027-01-03T18:00:00-03:00")
            self.assertEqual(plano["estados"], [])

    def test_identidade_divergente(self):
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "ficha é da conta", conta="@outra")
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "indica o SKU 061", sku="062")
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "ficha é do produto", produto="Outro")
        self.ficha(FICHA_ANTIGA)
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "versão V4", versao="V5")
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "pede nenhuma")
        self.auditoria(sku="SKU_070", account="@outra")
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "auditoria indica o SKU 070")

    def test_sku_sem_nenhuma_fonte(self):
        self.ficha(FICHA_CURTA)
        outra = self.raiz / "SLOT_06"
        self.pasta.rename(outra)
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "nem a ficha", pasta=str(outra))

    def test_modo_de_entrega(self):
        self.ficha(FICHA_ANTIGA.replace("CALENDARIO_RASCUNHO_OK", "ALOCACAO_DIRETA_APP_SEM_RASCUNHO"))
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "não é rascunho Web")
        self.ficha(FICHA_CURTA.replace("Studio Web (Grade Regular)", "Outra"))
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "Grade Regular")

    def test_bloqueio_e_dispensa_nominal(self):
        self.cfg["regras"]["bloqueios"] = [{"motivo": "Teste", "skus": ["061"]}]
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "lista 'Teste'")
        dispensa = {"sku": "061", "conta": "@outra", "registro": "fila X", "lista": "Teste"}
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "lista 'Teste'", dispensas=[dispensa])
        self.preparar(dispensas=[{**dispensa, "conta": "@teste"}])
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "lista 'Teste'",
                    dispensas=[{**dispensa, "conta": "@teste", "lista": "Outra"}])
        for ruim in ({"skus": "061"}, {"skus": ["060-065"]}, {"sku": ["061"]}, {}):
            self.cfg["regras"]["bloqueios"] = [{"motivo": "Ruim", **ruim}]
            self.recusa("ERRO", "mal preenchida")
        self.cfg["regras"]["bloqueios"] = [{"motivo": "Nome", "produtos": ["Cola-Epoxi"]}]
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "lista 'Nome'")
        self.cfg["regras"]["bloqueios"] = [{"motivo": "Retirado", "produtos": ["cola epoxi"], "sem_dispensa": True}]
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "Retirado", dispensas=[{**dispensa, "conta": "@teste", "lista": "Retirado"}])

    def test_exige_aprovacao(self):
        for campo in self.ordem["elegibilidade"]:
            eleg = {k: v for k, v in self.ordem["elegibilidade"].items() if k != campo}
            self.recusa("ERRO", "", elegibilidade=eleg)
        self.recusa("ERRO", "Gate 0", elegibilidade={**self.ordem["elegibilidade"], "g0_liberado": "sim"})

    def test_higiene(self):
        base = ("Cola que resolve pequenos reparos em casa.", "#TikTokShopVerao #Viral #ShopBR #Reparos #Casa")
        casos = {
            "carrinho laranja": (base[0] + " Garanta no carrinho  LARANJA!", base[1]),
            "corrompidos": ("Cola que resolve pequenos reparos em casa Ã© Ã¡", base[1]),
            "campanha encerrada": (base[0] + " 🎄", base[1]),
            "5 hashtags": (base[0], "#TikTokShopVerao #Viral #ShopBR #Reparos"),
            "4 diferentes": (base[0], "#TikTokShopVerao #Viral #viral #Reparos #Casa"),
            "campanha vigente": (base[0], "#Verao #Viral #ShopBR #Reparos #Casa"),
            "vedada": (base[0], "#TikTokShopVerao #CasaPratica #ShopBR #Reparos #Casa"),
            "malformada": (base[0], "#TikTokShopVerao Viral #ShopBR #Reparos #Casa"),
            "dentro da frase": (base[0] + " #extra", base[1]),
            "acima de": (base[0] + " x" * 2000, base[1])}
        for trecho, (legenda, tags) in casos.items():
            with self.subTest(trecho):
                self.recusa("ERRO", trecho, legenda_aprovada={
                    "texto": legenda, "hashtags": tags.split(), "aprovado_em": "2027-01-02"})
        for ruim in ("âœ¨", "âœ…", "âš¡", "â¤ï¸", "ep├│xi", "ð☀️ð"):
            self.assertTrue(p.MOJIBAKE.search(ruim), ruim)
        for bom in ("✨✅⚡❤️ ação à mão", "MAÇÃ, câmera e “tênis” – já"):
            self.assertFalse(p.MOJIBAKE.search(bom), bom)
        # Hashtag parecida com a vedada é outra hashtag, e acento normal não é texto corrompido.
        plano = self.preparar(legenda_aprovada={"texto": "Cola: fixação, ação\r\ne proteção À MÃO. Vale a pena verificar!",
                                                "hashtags": "#TikTokShopVerao #CasaPraticaNaRotina #a #b #ção".split(),
                                                "aprovado_em": "2027-01-02"})
        self.assertEqual(plano["origem_legenda"], "substituicao aprovada")

    def test_legenda_identifica_o_produto(self):
        for legenda, produto, certo in (
                ("Organize baldes no espaço livre embaixo do tanque.", "Armário de Tanque", False),
                ("Armário que organiza a lavanderia.", "Armário de Tanque", True),
                ("Um pote hermético com trava firme", "Potes Herméticos", True),
                ("Uma taça elegante", "Taças de Vidro", True),
                ("Quer um LED assim?", "LED 5W", True),
                ("Praticidade para o seu dia.", "Cola Epóxi 20g", False)):
            self.assertEqual(p.identifica(legenda, produto), certo, produto)
        self.ficha(FICHA_NOVA.replace("Cola que resolve", "Resolve"))
        self.recusa("ERRO", "não identifica o produto")
        plano = self.preparar(legenda_aprovada={"texto": "Resolve reparos.", "aprovado_em": "2027-01-02",
                                                "hashtags": "#TikTokShopVerao #a #b #c #d".split()})
        self.assertIn("a legenda aprovada não cita o nome do produto", plano["avisos"])

    def test_campos_e_tipos_da_ordem(self):
        for ruim in ({"conta": ["@teste"]}, {"produto": 1}, {"pasta": 5}, {"dispensas": 5}, {"correcoes": 5},
                     {"modo": "XYZ"}, {"gravar": "sim"}, {"ordem_id": "../x"}, {"elegibilidade": "ok"},
                     {"slot": "0001-01-01T00:00+10:00"},
                     {"legenda_aprovada": {"texto": "x", "hashtags": [1], "aprovado_em": "x"}}):
            with self.subTest(ruim):
                self.recusa("ERRO", "", **ruim)

    def test_versao_no_nome_da_pasta_e_aviso_de_slot(self):
        self.assertTrue(any("indica 'Dia 03" in a for a in self.preparar(slot="2027-01-09T07:30")["avisos"]))
        self.assertFalse(any("indica" in a for a in self.preparar()["avisos"]))
        nova = self.pasta.rename(self.raiz / "SLOT_06_SKU_061_COLA_V2")
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "versão V2", pasta=str(nova), versao="V1")
        self.assertEqual(self.preparar(pasta=str(nova), versao="V2")["versao"], "V2")

    def test_horario(self):
        plano = self.preparar(slot="2027-01-03T09:19")
        self.assertEqual((plano["programar_para"], plano["estados"]), (None, ["HORARIO_VENCIDO"]))
        self.assertEqual(self.preparar(slot="2027-01-03T09:20")["estados"], [])
        plano = self.preparar(slot="2027-01-03T08:00", horario_alternativo="2027-01-04T10:00")
        self.assertEqual(plano["programar_para"], "2027-01-04T10:00:00-03:00")
        self.assertEqual(self.preparar(slot="2027-01-03T21:00+00:00")["programar_para"], "2027-01-03T18:00:00-03:00")
        self.recusa("ERRO", "data e hora", slot="2027-01-03")

    def test_arquivos(self):
        certo = hashlib.sha256(mp4()).hexdigest()
        self.auditoria(mp4_sha256=certo.upper(), status_final="READY")
        self.assertIn("auditoria da pasta: READY", self.preparar()["avisos"])
        for reprovada in ("HOLD_TECH_FAIL", "REPROVADO"):
            self.auditoria(status_final=reprovada)
            self.recusa("ELEGIBILIDADE_DIVERGENTE", reprovada)
        self.auditoria(mp4_sha256="0" * 64)
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "mp4_sha256")
        self.assertIn("a auditoria da pasta tem um mp4_sha256 antigo", self.preparar(mp4_sha256=certo)["avisos"])
        (self.pasta / p.AUDITORIA).write_text("[]")
        self.recusa("ERRO", "formato inesperado")
        (self.pasta / p.AUDITORIA).unlink()
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "capa_sha256", capa_sha256="0" * 64)
        for corte in (40, -450):  # dentro do cabeçalho e dentro da imagem
            (self.pasta / p.VIDEO).write_bytes(mp4()[:corte])
            self.recusa("ERRO", "não é um MP4 completo")
        (self.pasta / p.VIDEO).write_bytes(mp4())
        (self.pasta / p.CAPA).write_bytes((self.pasta / p.CAPA).read_bytes()[:24])
        self.recusa("ERRO", "não é um PNG completo")
        (self.pasta / p.VIDEO).unlink()
        self.recusa("ERRO", "Arquivos ausentes")

    def test_revisao(self):
        self.recusa("ERRO", "draft_id", tipo="REVISAO")
        self.recusa("ERRO", "exige a lista correcoes", tipo="REVISAO", draft_id="257269756420")
        self.recusa("ERRO", "que aceita", tipo="REVISAO", draft_id="257269756420", correcoes=["video"])
        self.recusa("ERRO", "use REVISAO", draft_id="257269756420")
        self.assertEqual(self.preparar(tipo="REVISAO", draft_id="257269756420", correcoes=["musica"])["correcoes"],
                         ["musica"])

    def test_diario_impede_repeticao(self):
        diario, plano = p.Diario(self.raiz), self.preparar()
        diario.conferir(plano)
        diario.anotar(plano, "INTENCAO", contagem_antes=10)
        novo = {**plano, "ordem_id": "T-2"}

        def barra(trecho, **mudancas):
            with self.assertRaisesRegex(p.Recusa, trecho) as erro:
                diario.conferir({**novo, **mudancas})
            return erro.exception.parada

        self.assertTrue(barra("sem conclusão"))
        self.assertFalse(barra("vídeo já foi usado", conta="@outra"))
        diario.anotar(plano, "FECHAMENTO", codigos=["RECONCILIACAO_NECESSARIA"])  # gravação incerta também conta
        barra("já foi executada", ordem_id="T-1", tipo="REVISAO")
        barra("vídeo já foi usado")
        barra("menos de 48 h", mp4_sha256="outro", slot="2027-01-04T18:00:00-03:00", programar_para=None)
        barra("já usa este slot", mp4_sha256="outro")
        barra("já usa este slot", mp4_sha256="outro", slot="outro")  # mesmo horário programado
        diario.conferir({**novo, "mp4_sha256": "outro", "slot": "2027-01-05T18:00:00-03:00", "programar_para": None})
        diario.conferir({**novo, "tipo": "REVISAO"})
        registro = diario.registros()[0]
        self.assertEqual((registro["contagem_antes"], len(registro["historico"])), (10, 2))

    def test_formato_novo_e_produto_sem_sku(self):
        nova = """=== FICHA DO SLOT — SGP 3.0 (GRADE REGULAR / PRODUTO) ===
Conta: @teste
Modo: GRADE_REGULAR_STUDIO_WEB
Produto: Cola Epóxi 20g
SKU: 061
Versão: V2 — Outra
Data Alvo: Sex 01/01 · 08h30

--- LEGENDA OFICIAL ---
Cola que resolve pequenos reparos em casa.

#TikTokShopVerao #Viral #ShopBR #Reparos #Casa

--- ROTEIRO COMPLETO DE LOCUÇÃO ---
Texto falado.
"""
        self.ficha(nova)
        self.assertEqual(self.preparar(versao="V2")["descricao"], DESCRICAO)
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "indica o SKU 061", sku="SEM_SKU", versao="V2")
        outra = self.pasta.with_name("SLOT_02_10h30_COLA_V2")
        self.pasta.rename(outra)
        self.pasta = outra
        self.ficha(nova.replace("SKU: 061\n", ""))
        plano = self.preparar(sku="SEM_SKU", versao="V2", pasta=str(outra))
        self.assertEqual(plano["sku"], "SEM_SKU_colaepoxi20g")
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "nem a ficha", sku="061", versao="V2", pasta=str(outra))
        self.ficha(nova.replace("#Casa\n", "#Casa e mais\n"))
        self.recusa("ERRO", "hashtags", versao="V2", pasta=str(outra))

    def test_troca_de_campanha(self):
        self.cfg["regras"]["hashtags_obrigatorias"] = self.campanhas
        self.preparar(slot="2027-01-03T18:00")
        self.recusa("ERRO", "#TikTokShopBRLiquidaAnoNovo", slot="2027-01-04T09:00")

    def test_dispensa_de_48h(self):
        diario, plano = p.Diario(self.raiz), self.preparar()
        diario.anotar(plano, "FECHAMENTO", codigos=["RASCUNHO_SALVO"])
        outro = {**plano, "ordem_id": "T-2", "mp4_sha256": "x", "programar_para": "2027-01-04T18:00:00-03:00",
                 "slot": "2027-01-04T18:00:00-03:00"}
        with self.assertRaisesRegex(p.Recusa, "48 h"):
            diario.conferir(outro)
        diario.conferir({**outro, "dispensa_48h": "titular"})

    def test_revisao_de_musica_nao_barra_por_ficha_antiga(self):
        self.ficha(FICHA_NOVA.replace("#Reparos", "#TikTokShopNatal"))
        plano = self.preparar(tipo="REVISAO", draft_id="257269756420", correcoes=["musica"])
        self.assertTrue(any("hashtag vedada" in a for a in plano["avisos"]))
        self.recusa("ERRO", "hashtag vedada", tipo="REVISAO", draft_id="257269756420", correcoes=["descricao"])

    def test_gate_reprovado_vira_aviso(self):
        self.auditoria(gates={"G4_CAPA": "FAIL", "G1": {"status": "PASS"}, "G2": {"status": "FAIL"}})
        self.assertTrue(any("G4_CAPA, G2" in a for a in self.preparar()["avisos"]))

    def test_termo_pausado_no_proprio_texto(self):
        self.cfg["contas"]["@teste"] = {"pausados": ["Cola que"]}
        self.recusa("ELEGIBILIDADE_DIVERGENTE", "termo de um rascunho pausado")
        self.preparar(tipo="REVISAO", draft_id="257269756420", correcoes=["musica"])

    def test_pacote_ignora_testes(self):
        for nome in ("a.py", "config.json"):
            (self.raiz / nome).write_text("1")
        antes = abu.pacote_sha256(self.raiz)
        (self.raiz / "testes").mkdir()
        (self.raiz / "testes" / "t.py").write_text("1")
        self.assertEqual(abu.pacote_sha256(self.raiz), antes)
        (self.raiz / "x").mkdir()
        (self.raiz / "x" / "t.py").write_text("1")
        self.assertNotEqual(abu.pacote_sha256(self.raiz), antes)

    def test_titular_conclui_ordem_interrompida(self):
        diario, plano = p.Diario(self.raiz), self.preparar()
        diario.anotar(plano, "INTENCAO")
        self.assertTrue(diario.concluir("T-1", False, "conferi na lista"))
        self.assertFalse(diario.concluir("T-1", False, "de novo"))
        diario.conferir({**plano, "ordem_id": "T-2"})
        diario.anotar({**plano, "ordem_id": "T-2"}, "PRE_SALVAMENTO")
        diario.concluir("T-2", True, "existe")
        with self.assertRaisesRegex(p.Recusa, "vídeo já foi usado"):
            diario.conferir({**plano, "ordem_id": "T-3"})
        (self.raiz / "checkpoints" / "T-1.json").write_text("")
        with self.assertRaisesRegex(p.Recusa, "ilegível"):
            diario.conferir({**plano, "ordem_id": "T-3"})

    def test_trava_so_sai_com_liberacao(self):
        diario, plano = p.Diario(self.raiz), self.preparar()
        diario.travar("@teste", "INCLUSAO", "piloto falhou")
        with self.assertRaisesRegex(p.Recusa, "TRAVA_ABERTA: piloto falhou"):
            diario.conferir(plano)
        diario.conferir({**plano, "tipo": "REVISAO"})
        self.assertTrue(diario.liberar("@teste", "INCLUSAO", "conferido"))
        self.assertFalse(diario.liberar("@teste", "INCLUSAO", "de novo"))
        diario.conferir(plano)
        self.assertEqual(len(list((self.raiz / "travas").glob("liberada_*"))), 1)

    def test_comando_conferir_e_codigo_do_pacote(self):
        self.cfg["pasta_dados"] = str(self.raiz / "dados")
        config, arquivo = self.raiz / "config.json", self.raiz / "ordem.json"
        config.write_text(json.dumps(self.cfg), encoding="utf-8")
        ordem = {**self.ordem, "slot": "2099-01-03T18:00"}
        arquivo.write_text(json.dumps(ordem), encoding="utf-8")
        base = ["conferir", "--config", str(config), "--arquivo", str(arquivo)]
        codigo = abu.pacote_sha256(config=config)
        self.assertEqual(abu.main([*base, "--pacote-sha256", codigo]), 0)
        self.assertFalse((self.raiz / "dados").exists())  # o ensaio não deixa rastro
        self.assertEqual(abu.main([*base, "--arquivo-sha256", "0" * 64]), 1)
        self.assertEqual(abu.main([*base, "--arquivo-sha256", ""]), 1)
        self.assertEqual(abu.main([*base, "--pacote-sha256", ""]), 2)
        saida = subprocess.run([sys.executable, str(AQUI.parent / "abu.py"), *base], capture_output=True, text=True)
        self.assertEqual(json.loads(saida.stdout)["produto"], "Cola Epóxi 20g")  # a fila consegue ler
        p.Diario(self.raiz / "dados").travar("@teste", "INCLUSAO", "falhou")
        self.assertEqual(abu.main(base), 2)
        liberar = ["liberar", "--config", str(config), "--conta", "@teste", "--tipo", "INCLUSAO"]
        self.assertEqual(abu.main(liberar), 2)
        self.assertEqual(abu.main([*liberar, "--motivo", "conferido"]), 0)
        self.assertEqual(abu.main(base), 0)
        relativo = self.raiz / "relativo.json"
        relativo.write_text(json.dumps({**self.cfg, "pasta_dados": "%NAO_EXISTE%/abu"}), encoding="utf-8")
        self.assertEqual(abu.main([*base[:1], "--config", str(relativo), *base[3:]]), 2)
        config.write_text(json.dumps({**self.cfg, "mudou": 1}), encoding="utf-8")
        self.assertEqual(abu.main([*base, "--pacote-sha256", codigo]), 2)

    def test_disco(self):
        with self.assertRaisesRegex(p.Recusa, "DISCO_INSUFICIENTE"):
            p.conferir_disco(self.raiz, 10 ** 9)

    def test_config_real_quando_existir(self):
        real = AQUI.parent / "config.json"
        if not real.exists():
            self.skipTest("sem config.json")
        regras = copy.deepcopy(json.loads(real.read_text(encoding="utf-8"))["regras"])
        for sku in ("011", "032", "245", "253", "162", "224"):
            self.assertTrue(p.conferir_bloqueios(sku, "x", self.ordem, regras), sku)
        self.assertFalse(p.conferir_bloqueios("215", "x", self.ordem, regras))


if __name__ == "__main__":
    unittest.main()
