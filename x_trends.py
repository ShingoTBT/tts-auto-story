#!/usr/bin/env python3
"""
ニュース(アカウント2・芸能スポーツの回)用: X の日本のトレンドから「SNSで話題」のネタを作る(2026-11-01〜 ユーザー希望)

- X 公式 API(従量課金。console.x.com、開発者アカウント alleyoop-trend-news。月の上限 $25)
  - 日本のトレンド GET /2/trends/by/woeid/23424856($0.010/回)
  - そのトレンドの投稿を検索 GET /2/tweets/search/recent(投稿1件 $0.005。1回 POSTS_TO_READ 件)
- 毎回、ニュース記事のいちばん良い候補と X のトレンドを AI が比べ、話題性の高いほうを使う(ユーザー選択「B」)
- ニュース以外の話題(流行り言葉・ネットで盛り上がっていることなど)も対象(ユーザー選択「1」)
- X の規約に合わせて: 投稿の文はそのまま使わない・一般の人を特定しない・「X」ではなく「SNSで話題」と書く(ユーザー了承)
  API で取ったネタはこの自動投稿だけに使う(会員サイトなどには使わない。ユーザー了承 11-01)

使い方(確認用): python x_trends.py accounts/account2_news.yaml   … トレンドと、選ばれる候補を表示するだけ
"""

import json
import os
import re
import sys
import urllib.parse

import requests

X_API = "https://api.x.com/2"
JAPAN_WOEID = 23424856
POSTS_TO_READ = 20          # 1回 約 $0.10
PICK_MODEL = "claude-sonnet-4-6"

X_NOTE = ("【今回の作り方】このネタはニュース記事ではなく、SNSで今まさに話題になっている言葉です。"
          "下の「SNSの投稿」は、何が話題になっているか・どんな反応があるかを知るための材料です。"
          "多くの投稿に共通している話題・反応を中心に書き、1つの投稿だけにある少数の意見や、話の中心から外れた話は入れないこと。"
          "投稿の文をそのまま使わず、全部自分の言葉で書くこと。一般の人の名前・アカウント名・個人が特定できることは書かないこと。"
          "投稿に書かれているだけで確かめられないことは事実として断定せず、「〜とSNSで話題に」「〜という声も」のように書くこと。"
          "「X」「Twitter」「ツイート」という言葉は使わず「SNS」と書くこと。")


def _headers():
    token = os.environ.get("X_BEARER_TOKEN", "").strip()
    if not token:
        raise RuntimeError("X_BEARER_TOKEN がありません")
    return {"Authorization": f"Bearer {token}"}


def fetch_trends() -> list[dict]:
    """日本のトレンド。[{name, count}]"""
    r = requests.get(f"{X_API}/trends/by/woeid/{JAPAN_WOEID}", headers=_headers(), timeout=30)
    if not r.ok:
        tok = os.environ.get("X_BEARER_TOKEN", "").strip()
        # 合鍵そのものは出さない。形だけ(長さ・先頭が AAAA か)を出して、貼り間違いを見分ける
        print(f"  X API エラー {r.status_code}: {r.text[:300]} (合鍵の長さ {len(tok)}・先頭AAAA {tok.startswith('AAAA')})")
    r.raise_for_status()
    out = []
    for t in r.json().get("data", []):
        name = (t.get("trend_name") or t.get("name") or "").strip()
        if name:
            out.append({"name": name, "count": t.get("tweet_count") or t.get("post_count") or 0})
    return out


def search_posts(name: str, limit: int = POSTS_TO_READ) -> list[str]:
    """そのトレンドの日本語の投稿(リポスト・返信は除く)。本文だけ、アカウント名と URL は消す"""
    q = f'"{name}"' if " " in name and not name.startswith("#") else name
    query = f"{q} lang:ja -is:retweet -is:reply"
    r = requests.get(f"{X_API}/tweets/search/recent", headers=_headers(), timeout=30, params={
        "query": query, "max_results": limit, "sort_order": "relevancy",
        "tweet.fields": "public_metrics",
    })
    r.raise_for_status()
    posts = []
    for p in r.json().get("data", []):
        text = re.sub(r"@\w+", "", p.get("text") or "")
        text = re.sub(r"https?://\S+", "", text).strip()
        if text:
            m = p.get("public_metrics") or {}
            posts.append((m.get("like_count", 0) + m.get("retweet_count", 0) * 2, text))
    posts.sort(key=lambda x: -x[0])
    return [t for _, t in posts]


def choose(news_items: list[dict], trends: list[dict], recent_posts: list[str], topic: str, force_x=False, extra_rules=None):
    """ニュースのいちばん良い候補(先頭数件)と X のトレンドを比べる。X を使うならトレンドの名前、ニュースなら None"""
    import anthropic
    from generate import claude_extra_params

    news = "\n".join(f"- {i['keyword']}" for i in news_items[:5]) or "(なし)"
    trend_list = "\n".join(f"{n}: {t['name']}" + (f"(投稿数 {t['count']})" if t["count"] else "")
                           for n, t in enumerate(trends[:30]))
    recent = "\n".join(f"- {t}" for t in recent_posts[:30]) or "(なし)"
    prompt = (
        "TikTok のニュースアカウント（主に「" + topic + "」、ほかにネットで話題のことも扱う）で、次に1本投稿します。\n"
        "下の「ニュース記事の候補」と「SNSのトレンド」を比べて、TikTok でバズりやすい（見られて、コメントが集まりやすい）ほうを選んでください。\n"
        "バズりやすいネタ: 賛否が分かれる（許せる？許せない？・アリ？ナシ？で聞ける）、思わずツッコミたくなる・驚きがある、"
        "誰もが知っている有名人やブランドが関わる、自分の体験や意見を言いたくなる、"
        "大きなスポーツの大会・試合・レース（駅伝、競馬のG1、日本代表戦、日本シリーズなど）の結果や名場面（11-02 ユーザー「全てバズりそうだった」）。\n"
        "バズりにくいネタ（選ばない）: 季節の決まり文句だけのもの（「あと2ヶ月」「11月」など）、番組名・定期イベント名だけで中身が分からないもの、ファンの少ないジャンルの内輪の話。\n"
        "ただし、人気アイドル（STARTO・旧ジャニーズ系、K-POP、坂道グループなど）や人気アーティストのファン向けの話題は、ファンの数が多いのでバズりやすいネタとして選んでよい（11-01 ユーザー希望）。\n"
        "SNSのトレンドを選んでよいのは次をすべて満たすものだけ:\n"
        "- 芸能・スポーツ・エンタメ、または誰でも話に乗れるネットの流行り（流行り言葉・季節の話題・盛り上がっている出来事など）\n"
        "- 政治・選挙・宗教・事件・事故・訃報・病気・災害・誰かが責められている話（炎上・不祥事・謝罪）ではない\n"
        "- 一般の人個人が話の中心ではない\n"
        "- 意味が分からない単語だけのもの（略語・ゲームのイベント名だけなど）ではない。人気アイドル・アーティストのファンの間の話題（メンバーの愛称・ライブ・番組出演など）は、何の話か投稿から分かるならOK。"
        "選手名・馬名・チーム名も、同じ時間のトレンドに大会名・レース名があるなど大きな試合・レースの話だと分かるならOK\n"
        "- 同じ出来事のトレンドが複数あるときは、大会名・レース名など何の話か一番分かるものを選ぶ（例: 馬名より「#天皇賞・秋」）\n"
        "- 直近の投稿と同じ人物・出来事ではない\n"
        + "".join(f"- {r}\n" for r in (extra_rules or []))   # 11-05〜 アカウント設定の x_pick_rules
        + ("今回は、条件を満たすトレンドがあれば必ずトレンドから選んでください。\n" if force_x else "")
        + "回答は JSON 1つだけ: トレンドを選ぶなら {\"pick\": \"trend\", \"index\": 番号}、ニュース記事のほうがよければ {\"pick\": \"news\"}。説明は書かない。\n\n"
        f"【ニュース記事の候補（良い順）】\n{news}\n\n【SNSのトレンド】\n{trend_list}\n\n【直近の投稿】\n{recent}"
    )
    r = anthropic.Anthropic().messages.create(model=PICK_MODEL, max_tokens=100, **claude_extra_params(PICK_MODEL),
                                              messages=[{"role": "user", "content": prompt}])
    text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    ans = json.loads(text[text.index("{"):text.rindex("}") + 1])
    if ans.get("pick") == "trend":
        idx = int(ans["index"])
        if 0 <= idx < len(trends):
            return trends[idx]["name"]
    return None


def build_candidate(name: str) -> dict | None:
    posts = search_posts(name)
    print(f"  SNSの投稿を {len(posts)} 件読みました")
    if len(posts) < 5:
        return None
    body = "\n".join(f"・{p[:280]}" for p in posts)
    # 11-12〜 X の投稿でよく一緒に使われているハッシュタグ(多い順)。投稿のハッシュタグに入れる(generate_news.py)
    counts = {}
    for p in posts:
        for t in dict.fromkeys(re.findall(r"#[^\s#、。!！?？]+", p)):
            counts[t] = counts.get(t, 0) + 1
    co_tags = [t for t, n in sorted(counts.items(), key=lambda x: -x[1]) if n >= 3 and t != name]
    return {
        "keyword": name,
        "article_url": "https://x.com/search?q=" + urllib.parse.quote(name),
        "article_source": "X トレンド",
        "article_text": (f"【SNSで話題の言葉】{name}\n\n【SNSの投稿（材料。そのまま使わない・個人を特定しない）】\n{body}")[:4000],
        "x_note": X_NOTE,
        "x_tags": ([name] if name.startswith("#") else []) + co_tags[:3],
    }


def try_x_candidate(news_items, recent_posts, recent_keywords, topic, force_x=False, extra_rules=None):
    """X のトレンドのほうが良ければ trend_candidate を返す。ニュースのほうが良い・失敗したときは None"""
    trends = [t for t in fetch_trends() if t["name"] not in recent_keywords]
    print(f"X の日本のトレンド: {len(trends)}件(例: {[t['name'] for t in trends[:8]]})")
    if not trends:
        return None
    name = choose(news_items, trends, recent_posts, topic, force_x, extra_rules)
    if not name:
        print("  → 今回はニュース記事のほうを使います")
        return None
    print(f"  → X のトレンド「{name}」を使います")
    return build_candidate(name)


THREADS_POSTS_TO_READ = 10   # Threads 用は1回 約 $0.06(トレンド 0.01 + 投稿10件 0.05)

THREADS_X_NOTE = (
    "下の「SNSで今話題のこと」を題材に借りて、オマージュした投稿を1本作ってください。\n"
    "- 何が話題で、どこで意見が分かれているかをつかみ、自分の言葉で新しく書く。材料の文や言い回しを写さない\n"
    "- 日常の「あるある」や「これってアリ？ナシ？」に置き換えるか、話題への素朴な感想・疑問として書く\n"
    "- 実在の人物・団体・商品について、材料に無い事実を作らない。悪口を書かない。確かめられないことは「〜って話題になってるけど」のようにぼかす\n"
    "- 自分が現地に行った・買った・本人に会ったなど、実在の出来事に関わる体験を作らない\n"
    "- 一般の人の名前・アカウント名・個人が分かることを書かない。「X」「Twitter」「ツイート」と書かず「SNS」と書く\n"
    "- 初めて読む人にも何の話か分かるように書く。文字数・改行などの決まりは指示文のとおり\n")


def pick_for_threads(recent_names: list[str], recent_titles: list[str]) -> dict | None:
    """Threads(クセツヨ)用: 意見が集まりそうなトレンドを1つ選び、{name, posts} を返す。合うものが無ければ None"""
    import anthropic
    from generate import claude_extra_params

    trends = [t for t in fetch_trends() if t["name"] not in recent_names][:40]
    if not trends:
        return None
    trend_list = "\n".join(f"{n}: {t['name']}" + (f"(投稿数 {t['count']})" if t["count"] else "") for n, t in enumerate(trends))
    prompt = (
        "Threads の「人間関係・マナー・お金・価値観の違いで意見が分かれる話」のアカウントで、SNSのトレンドを題材に1本投稿します。\n"
        "読んだ人が自分の意見や体験をコメントしたくなるトレンドを1つ選んでください。\n"
        "- 良い: 賛否が分かれる、誰でも自分の話として語れる（食べ物・買い物・仕事・家族・季節の行事・流行り言葉・話題の番組や作品など）\n"
        "- 選ばない: 政治・選挙・宗教・事件・事故・訃報・病気・災害・炎上や不祥事や謝罪・一般の個人が中心の話・"
        "意味が分からない単語・ゲームなどの内輪の話・お祝いのハッシュタグ・成人向け\n"
        "- 最近の投稿と同じ話は選ばない。下の「最近使ったトレンド」と同じ番組・出来事は、呼び方や略し方が違っても選ばない\n"
        "合うものが無ければ無理に選ばない。\n"
        "回答は JSON 1つだけ: {\"index\": 番号}、無ければ {\"index\": -1}。説明は書かない。\n\n"
        f"【最近使ったトレンド】{'、'.join(recent_names[-12:]) or '(なし)'}\n\n"
        f"【トレンド】\n{trend_list}\n\n【最近の投稿】\n" + ("\n".join(f"- {t}" for t in recent_titles) or "(なし)")
    )
    r = anthropic.Anthropic().messages.create(model=PICK_MODEL, max_tokens=100, **claude_extra_params(PICK_MODEL),
                                              messages=[{"role": "user", "content": prompt}])
    text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    idx = int(json.loads(text[text.index("{"):text.rindex("}") + 1])["index"])
    if not 0 <= idx < len(trends):
        return None
    name = trends[idx]["name"]
    posts = search_posts(name, THREADS_POSTS_TO_READ)
    return {"name": name, "posts": posts} if len(posts) >= 4 else None


if __name__ == "__main__":
    import yaml
    cfg = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
    for t in fetch_trends()[:30]:
        print(t)
