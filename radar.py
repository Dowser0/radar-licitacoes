"""Radar de licitações: busca editais abertos no PNCP, filtra por cliente e resume com IA (Google Gemini).

Uso:
  python radar.py --dias 1                # busca, filtra e resume (precisa de GEMINI_API_KEY)
  python radar.py --dias 1 --sem-ia       # só busca e pré-filtra por palavra-chave (grátis)
"""
import argparse
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import List, Optional

import requests
from pydantic import BaseModel

PNCP = "https://pncp.gov.br/api/consulta/v1"
PNCP_COMPRAS = "https://pncp.gov.br/api/pncp/v1/orgaos"
# Modalidades mais comuns para pequenas empresas: 6 = pregão eletrônico, 8 = dispensa.
MODALIDADES = [6, 8]
MODELO = os.environ.get("RADAR_MODELO", "gemini-flash-lite-latest")
AQUI = Path(__file__).parent


def normalizar(txt: str) -> str:
    txt = unicodedata.normalize("NFKD", txt or "").encode("ascii", "ignore").decode()
    return txt.lower()


def get_json(url: str, params: dict, tentativas: int = 8):
    """GET no PNCP com calma: o portal limita pedidos por minuto (erro 429)."""
    for i in range(tentativas):
        time.sleep(0.5)
        try:
            r = requests.get(url, params=params, timeout=60)
        except requests.RequestException as e:
            print(f"PNCP sem resposta ({type(e).__name__}); tentando de novo", file=sys.stderr)
            time.sleep(10 * (i + 1))
            continue
        if r.status_code == 204:  # sem resultados
            return None
        if r.status_code == 200:
            return r.json()
        espera = int(r.headers.get("Retry-After", "0") or 0) or min(15 * (i + 1), 90)
        print(f"PNCP respondeu {r.status_code}; esperando {espera}s", file=sys.stderr)
        time.sleep(espera)
    raise RuntimeError(f"PNCP não respondeu depois de {tentativas} tentativas: {url}")


def buscar_abertas(uf: str, modalidade: int, data_final: str):
    """Contratações com proposta aberta até data_final (AAAAMMDD), paginando tudo."""
    pagina = 1
    while True:
        dados = get_json(f"{PNCP}/contratacoes/proposta", {
            "dataFinal": data_final, "codigoModalidadeContratacao": modalidade,
            "uf": uf, "pagina": pagina, "tamanhoPagina": 50,
        })
        if not dados:
            return
        yield from dados.get("data", [])
        if pagina >= dados.get("totalPaginas", 1):
            return
        pagina += 1


def buscar_itens(c: dict) -> list:
    cnpj = c["orgaoEntidade"]["cnpj"]
    url = f"{PNCP_COMPRAS}/{cnpj}/compras/{c['anoCompra']}/{c['sequencialCompra']}/itens"
    try:
        return get_json(url, {"pagina": 1, "tamanhoPagina": 50}) or []
    except requests.RequestException:
        return []


def pre_filtro(c: dict, cliente: dict, desde: date) -> bool:
    """Filtro barato por palavra-chave, valor e data de publicação, antes de gastar com IA.
    Pega só o que foi publicado de `desde` até ontem, para não repetir edital em dias seguidos."""
    pub = (c.get("dataPublicacaoPncp") or "")[:10]
    if not pub or pub < desde.isoformat() or pub >= date.today().isoformat():
        return False
    valor = c.get("valorTotalEstimado") or 0
    if valor and valor < cliente.get("valor_minimo", 0):
        return False
    texto = normalizar(c.get("objetoCompra", "") + " " + (c.get("informacaoComplementar") or ""))
    return any(normalizar(p) in texto for p in cliente["palavras_chave"])


class Avaliacao(BaseModel):
    relevante: bool
    motivo: str
    resumo: str
    itens_principais: List[str]
    documentos_exigidos: List[str]


PROMPT = """Você ajuda uma pequena empresa a achar licitações públicas que ela consegue atender.

Empresa: {nome}
O que vende: {vende}

Edital (dados do PNCP):
{edital}

Itens da compra:
{itens}

Responda:
- relevante: true só se a empresa vende o que é pedido na maior parte do edital (não basta uma palavra em comum).
- motivo: uma frase curta explicando.
- resumo: 2 a 3 frases simples, em português, dizendo quem compra, o quê e quanto.
- itens_principais: até 5 itens com quantidade, quando houver.
- documentos_exigidos: os que aparecerem nos dados; se não aparecerem, deixe vazio (não invente)."""


def avaliar(client, cliente: dict, c: dict, itens: list) -> Optional[Avaliacao]:
    edital = {k: c.get(k) for k in [
        "objetoCompra", "informacaoComplementar", "modalidadeNome", "valorTotalEstimado",
        "dataAberturaProposta", "dataEncerramentoProposta", "srp"]}
    edital["orgao"] = c["orgaoEntidade"].get("razaoSocial")
    edital["cidade"] = f"{c['unidadeOrgao'].get('municipioNome')}/{c['unidadeOrgao'].get('ufSigla')}"
    itens_txt = "\n".join(
        f"- {i.get('descricao')} | qtd {i.get('quantidade')} {i.get('unidadeMedida') or ''} | "
        f"R$ {i.get('valorUnitarioEstimado')}" for i in itens[:30]) or "(não informado)"
    from google.genai import types
    prompt = PROMPT.format(
        nome=cliente["nome"], vende=cliente["o_que_vende"],
        edital=json.dumps(edital, ensure_ascii=False, indent=1), itens=itens_txt)
    try:
        resp = client.models.generate_content(
            model=MODELO,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=Avaliacao,
                temperature=0,
            ),
        )
    except Exception as e:  # erro de rede/cota: pula este edital e segue
        print(f"IA falhou em {c['numeroControlePNCP']}: {e}", file=sys.stderr)
        raise
    return resp.parsed


class Palavras(BaseModel):
    palavras_chave: List[str]


def gerar_palavras(client, vende: str) -> List[str]:
    """Transforma o texto livre do cadastro em palavras para o pré-filtro."""
    from google.genai import types
    resp = client.models.generate_content(
        model=MODELO,
        contents=("Uma empresa descreveu o que vende. Liste de 10 a 25 palavras ou expressões curtas, "
                  "em português, sem acento obrigatório, que apareceriam no título de um edital de "
                  "licitação para comprar esses produtos (inclua sinônimos usados pelo governo, como "
                  "'material de expediente'). Evite palavras genéricas como 'material' ou 'serviço' sozinhas.\n\n"
                  f"O que vende: {vende}"),
        config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=Palavras, temperature=0),
    )
    return [p for p in resp.parsed.palavras_chave if len(p) >= 3]


UFS_BR = ("AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO").split()


def carregar_clientes(client) -> list:
    url = os.environ.get("APPS_SCRIPT_URL")
    if not url:
        return json.loads((AQUI / "clientes.json").read_text())
    r = requests.get(url, params={"acao": "clientes", "token": os.environ["RADAR_TOKEN"]}, timeout=60)
    r.raise_for_status()
    clientes = []
    for i, cl in enumerate(r.json()):
        ufs = [u for u in re.findall(r"[A-Za-z]{2}", str(cl.get("ufs", "")).upper()) if u in UFS_BR][:3]
        if not ufs or not cl.get("email") or not cl.get("vende"):
            continue
        minimo = re.sub(r"[^0-9,]", "", str(cl.get("minimo") or "")).split(",")[0]
        clientes.append({
            "id": f"cliente-{i + 2}", "nome": cl.get("empresa") or "sua empresa", "email": cl["email"],
            "o_que_vende": cl["vende"], "ufs": ufs, "valor_minimo": int(minimo or 0),
            "palavras_chave": gerar_palavras(client, cl["vende"]) if client else [],
        })
    return clientes


def enviar(cliente: dict, assunto: str, texto: str):
    url = os.environ.get("APPS_SCRIPT_URL")
    if not url:
        return
    r = requests.post(url, params={"acao": "enviar", "token": os.environ["RADAR_TOKEN"]},
                      json={"para": cliente["email"], "assunto": assunto, "texto": texto}, timeout=60)
    r.raise_for_status()
    print(f"  e-mail enviado para {cliente['id']}: {r.text[:80]}", file=sys.stderr)


def brl(v) -> str:
    if not v:
        return "não informado"
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def link(c: dict) -> str:
    cnpj = c["orgaoEntidade"]["cnpj"]
    return f"https://pncp.gov.br/app/editais/{cnpj}/{c['anoCompra']}/{c['sequencialCompra']}"


def montar_email(cliente: dict, achados: list) -> str:
    linhas = [f"Olá! Encontramos {len(achados)} licitação(ões) aberta(s) para {cliente['nome']}.\n"]
    for c, av in achados:
        u = c["unidadeOrgao"]
        linhas += [
            f"■ {c['orgaoEntidade'].get('razaoSocial')} ({u.get('municipioNome')}/{u.get('ufSigla')})",
            f"  {av.resumo if av else c.get('objetoCompra')}",
            f"  Valor estimado: {brl(c.get('valorTotalEstimado'))}",
            f"  Propostas até: {(c.get('dataEncerramentoProposta') or '')[:16].replace('T', ' ')}",
        ]
        if av and av.itens_principais:
            linhas.append("  Itens: " + "; ".join(av.itens_principais))
        if av and av.documentos_exigidos:
            linhas.append("  Documentos: " + "; ".join(av.documentos_exigidos))
        linhas += [f"  Edital: {link(c)}", ""]
    linhas.append("Radar de Licitações. Para parar de receber, responda este e-mail com a palavra CANCELAR.")
    return "\n".join(linhas)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=1, help="editais publicados nos últimos N dias")
    ap.add_argument("--sem-ia", action="store_true")
    ap.add_argument("--saida", default=str(AQUI / "saida"))
    args = ap.parse_args()

    desde = date.today() - timedelta(days=args.dias)
    data_final = (date.today() + timedelta(days=60)).strftime("%Y%m%d")
    client = None
    if not args.sem_ia:
        from google import genai
        from google.genai import types
        # v1beta: é onde ficam os apelidos "-latest" dos modelos
        client = genai.Client(http_options=types.HttpOptions(api_version="v1beta"))  # chave: GEMINI_API_KEY
    clientes = carregar_clientes(client)
    print(f"{len(clientes)} cliente(s) ativos", file=sys.stderr)
    if not clientes:
        return

    cache = {}
    for uf in sorted({uf for cl in clientes for uf in cl["ufs"]}):
        for m in MODALIDADES:
            try:
                for c in buscar_abertas(uf, m, data_final):
                    cache[c["numeroControlePNCP"]] = c
            except RuntimeError as e:  # um estado fora do ar não derruba o dia inteiro
                print(f"AVISO: {uf} modalidade {m} ficou incompleto: {e}", file=sys.stderr)
    print(f"{len(cache)} editais abertos lidos do PNCP", file=sys.stderr)

    Path(args.saida).mkdir(exist_ok=True)
    for cliente in clientes:
        candidatos = [c for c in cache.values()
                      if c["unidadeOrgao"].get("ufSigla") in cliente["ufs"] and pre_filtro(c, cliente, desde)]
        print(f"{cliente['id']}: {len(candidatos)} passaram no pré-filtro", file=sys.stderr)
        achados = []
        for c in candidatos:
            av = None
            if client:
                try:
                    av = avaliar(client, cliente, c, buscar_itens(c))
                except Exception:
                    # Na dúvida, manda o edital sem resumo: melhor que perder uma venda.
                    achados.append((c, None))
                    continue
                if not av or not av.relevante:
                    print(f"  descartado: {c.get('objetoCompra','')[:70]} ({av.motivo if av else 'recusa'})",
                          file=sys.stderr)
                    continue
            achados.append((c, av))
        if not achados:
            continue
        texto = montar_email(cliente, achados)
        (Path(args.saida) / f"{cliente['id']}-{date.today()}.txt").write_text(texto)
        assunto = f"{len(achados)} licitação(ões) aberta(s) para {cliente['nome']}"
        enviar(cliente, assunto, texto)
        if not os.environ.get("APPS_SCRIPT_URL"):
            print(texto)


if __name__ == "__main__":
    main()
