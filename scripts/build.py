#!/usr/bin/env python3
"""
Ежемесячная сборка сайта utkirstar.github.io.

1. Берёт свежие данные из OpenAlex (h-index, цитирования, новые публикации).
2. Проверяет их на здравый смысл; если что-то не так — оставляет прошлые данные.
3. Собирает index.html из src/template.html + src/content.json.
4. Обновляет дату в sitemap.xml.

Только стандартная библиотека Python, без установки пакетов.
"""
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://utkirstar.github.io/"
API = "https://api.openalex.org"
RECENT_N = 6
KEEP_TYPES = {"article", "review", "book", "book-chapter", "letter"}


def warn(msg):
    """В GitHub Actions предупреждение видно в отчёте о запуске, но запуск не падает."""
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "ВНИМАНИЕ: "
    print(prefix + msg)


def path(*p):
    return os.path.join(ROOT, *p)


def esc(s):
    return html.escape(str(s), quote=True)


# ---------------------------------------------------------------- OpenAlex

def get_json(url, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": "utkirstar.github.io site builder"})
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.load(r)
        except Exception as e:  # network hiccup: wait and retry
            last = e
            time.sleep(5 * (i + 1))
    raise last


SUB = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
SUP = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")


def clean_title(t):
    t = t or ""
    t = re.sub(r"<sub>(.*?)</sub>", lambda m: m.group(1).translate(SUB)
               if re.fullmatch(r"[0-9+\-=()]+", m.group(1)) else m.group(1), t, flags=re.I | re.S)
    t = re.sub(r"<sup>(.*?)</sup>", lambda m: m.group(1).translate(SUP)
               if re.fullmatch(r"[0-9+\-=()]+", m.group(1)) else m.group(1), t, flags=re.I | re.S)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    t = re.sub(r"\s+", " ", t).strip()
    return fix_formulas(t)


def fix_formulas(t):
    """'TiO 2' -> 'TiO₂', 'Fe 3 BO 6' -> 'Fe₃BO₆' (в OpenAlex индексы иногда теряются)."""
    def sub(m):
        word, digits = m.group(1), m.group(3)
        if word.isupper() and len(word) >= 4:  # COVID 19, SARS 2 и т.п. не трогаем
            return m.group(0)
        return m.group(1) + digits.translate(SUB)
    t = re.sub(r"\b([A-Za-z]*?([A-Z][a-z]?)) (\d{1,2})(?=[\s,.;:)\]–-]|$)", sub, t)
    return re.sub(r"([₀-₉]) (?=(?:[A-Z][a-z]?)+[₀-₉])", r"\1", t)


def fetch(author_id):
    a = get_json(f"{API}/authors/{author_id}")
    stats = a.get("summary_stats") or {}
    params = urllib.parse.urlencode({
        "filter": f"author.id:{author_id}",
        "sort": "publication_date:desc",
        "per-page": 50,
        "select": "id,doi,display_name,publication_year,publication_date,type,primary_location,authorships",
    })
    w = get_json(f"{API}/works?{params}")
    works = []
    for it in w.get("results", []):
        if it.get("type") not in KEEP_TYPES:
            continue
        title = clean_title(it.get("display_name"))
        if not title:
            continue
        loc = it.get("primary_location") or {}
        src = loc.get("source") or {}
        doi = (it.get("doi") or "").replace("https://doi.org/", "")
        link = f"https://doi.org/{doi}" if doi else (loc.get("landing_page_url") or it.get("id"))
        pos, n_auth = "middle", len(it.get("authorships") or [])
        for au in it.get("authorships") or []:
            if ((au.get("author") or {}).get("id") or "").endswith(author_id):
                pos = au.get("author_position") or "middle"
        role = "first" if (pos == "first" or n_auth == 1) else ("senior" if pos == "last" else "co")
        works.append({
            "title": title,
            "journal": clean_title(src.get("display_name")),
            "year": it.get("publication_year"),
            "date": it.get("publication_date"),
            "doi": doi,
            "link": link,
            "role": role,
        })
    return {
        "h_index": stats.get("h_index"),
        "cited_by": a.get("cited_by_count"),
        "works_count": a.get("works_count"),
        "works": works,
        "fetched": datetime.date.today().isoformat(),
    }


def sane(new, old):
    """Не даём сломанным данным попасть на сайт (например, если OpenAlex разбил профиль)."""
    if not new.get("h_index") or not new.get("cited_by") or not new.get("works"):
        return False, "пустые данные"
    if old:
        if new["h_index"] < old["h_index"] - 2:
            return False, f"h-index упал {old['h_index']} -> {new['h_index']}"
        if new["cited_by"] < 0.8 * old["cited_by"]:
            return False, f"цитирования упали {old['cited_by']} -> {new['cited_by']}"
    return True, "ok"


# ---------------------------------------------------------------- rendering

def ru_plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def ru_years(n):
    if n % 10 == 1 and n % 100 != 11:
        return "год"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "года"
    return "лет"


def years_phrase(lang, n):
    return {"ru": f"{n} {ru_years(n)}", "uz": str(n), "en": str(n)}[lang]


def num(n, lang):
    s = f"{int(n):,}"
    return s if lang == "en" else s.replace(",", " ")


def pub_item(year, journal, title, role, role_label, link, doi):
    lead = " lead" if role in ("first", "senior") else ""
    link_html = ""
    if link:
        label = f"doi {esc(doi)}" if doi else "OpenAlex"
        link_html = f'<a class="doi" href="{esc(link)}" target="_blank" rel="noopener">{label}</a>'
    jr = f'<span class="jr">{esc(journal)}</span>' if journal else ""
    return (f'<article class="pub"><div class="yr">{esc(year or "")}</div><div>{jr}'
            f'<h3>{esc(title)}</h3><div class="meta"><span class="role-chip{lead}">{esc(role_label)}</span>'
            f'{link_html}</div></div></article>')


def render_lang(lang, c, oa, today):
    t = c["text"][lang]
    m = c["manual"]
    years = today.year - int(m["career_start_year"])

    texts = {k: v for k, v in t.items() if isinstance(v, str)}
    texts["lede"] = texts["lede"].replace("{Y}", years_phrase(lang, years))

    years_label = t["m_years"].replace("{years_word}", ru_years(years)) if lang == "ru" else t["m_years"]
    tiles = [(m["scopus_h"], t["m_scopus_h"], False),
             (m["wos_h"], t["m_wos_h"], False),
             (m["scholar_h"], t["m_scholar_h"], False),
             (m["scopus_pubs"], t["m_scopus_pubs"].replace("{pubs_word}", ru_plural(m["scopus_pubs"], "публикация", "публикации", "публикаций")), False)]
    if oa:
        tiles.append((num(oa["cited_by"], lang), t["m_oa_cit"], True))
    tiles.append((years, years_label, True))
    metrics = "".join(
        f'<div class="metric{" auto" if auto else ""}"><div class="v">{esc(v)}</div><div class="l">{esc(l)}</div></div>'
        for v, l, auto in tiles)

    dirs = "".join(
        '<article class="dir"><div class="tags">' + "".join(f'<span class="tag">{esc(x)}</span>' for x in d["t"])
        + f'</div><h3>{esc(d["h"])}</h3><p>{esc(d["p"])}</p></article>' for d in t["dirs"])

    pubs = "".join(pub_item(p["y"], p["j"], p["t"], p["r"], t["roles"][p["r"]], "https://doi.org/" + p["d"], p["d"])
                   for p in c["selected_publications"])

    recent = ""
    if oa:
        featured = {p["d"].lower() for p in c["selected_publications"]}
        featured |= {d.lower() for d in c.get("recent_exclude_dois", [])}
        seen, items = set(), []
        for w in oa["works"]:
            key = re.sub(r"\W+", "", w["title"].lower())
            if (w["doi"] and w["doi"].lower() in featured) or key in seen:
                continue
            seen.add(key)
            items.append(w)
            if len(items) >= RECENT_N:
                break
        recent = "".join(pub_item(w["year"], w["journal"], fix_formulas(w["title"]), w["role"], t["roles"][w["role"]],
                                  w["link"], w["doi"]) for w in items)

    projs = "".join(f'<div class="proj"><div class="code">{esc(p["c"])}</div><div><h3>{esc(p["h"])}</h3>'
                    f'<p>{esc(p["p"])}</p></div></div>' for p in t["projs"])
    servs = "".join(f"<li><span>{esc(s)}</span></li>" for s in t["servs"])

    if not oa:  # без данных OpenAlex убираем подписи об автообновлении
        texts["metrics_note"] = ""
        texts["recent_note"] = ""
    return {"t": texts, "h": {"metrics": metrics, "dirs": dirs, "pubs": pubs, "recent": recent,
                              "projs": projs, "servs": servs}}


def build(c, oa, today):
    tpl = open(path("src", "template.html"), encoding="utf-8").read()
    page = {lang: render_lang(lang, c, oa, today) for lang in ("ru", "uz", "en")}
    ru = page["ru"]
    out = re.sub(r"\{\{t:([a-z_]+)\}\}", lambda m: ru["t"].get(m.group(1), ""), tpl)
    out = re.sub(r"\{\{h:([a-z_]+)\}\}", lambda m: ru["h"].get(m.group(1), ""), out)
    out = out.replace("{{TG}}", esc(c["telegram"]))
    page_json = json.dumps(page, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    out = out.replace("{{PAGE_JSON}}", page_json)
    left = re.findall(r"\{\{[^}]+\}\}", out)
    if left:
        sys.exit(f"ОШИБКА: в шаблоне остались незаполненные поля {left}")
    open(path("index.html"), "w", encoding="utf-8").write(out)

    open(path("sitemap.xml"), "w", encoding="utf-8").write(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url>\n    <loc>{SITE}</loc>\n    <lastmod>{today.isoformat()}</lastmod>\n"
        "    <changefreq>monthly</changefreq>\n    <priority>1.0</priority>\n  </url>\n</urlset>\n")


def main():
    c = json.load(open(path("src", "content.json"), encoding="utf-8"))
    cache_file = path("data", "openalex.json")
    old = json.load(open(cache_file, encoding="utf-8")) if os.path.exists(cache_file) else None
    today = datetime.date.today()

    oa = old
    if "--offline" not in sys.argv:
        try:
            new = fetch(c["openalex_author"])
            ok, why = sane(new, old)
            if ok:
                oa = new
                os.makedirs(path("data"), exist_ok=True)
                json.dump(new, open(cache_file, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            else:
                warn(f"новые данные OpenAlex отклонены ({why}), на сайте оставлены прошлые.")
        except Exception as e:
            warn(f"OpenAlex недоступен ({e}), на сайте оставлены прошлые данные.")

    build(c, oa, today)
    if oa:
        print(f"Готово: h-index {oa['h_index']}, цитирований {oa['cited_by']}, работ {oa['works_count']} "
              f"(данные OpenAlex от {oa['fetched']}).")
    else:
        print("Готово без данных OpenAlex.")


if __name__ == "__main__":
    main()
