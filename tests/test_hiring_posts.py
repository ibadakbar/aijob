from agent.discovery.jobs import hiring_posts as hp

POST = """🚀 WE ARE HIRING – FULL STACK DEVELOPER (REACT.JS)
Location: Qatar
MAS7i HR Consultancy is hiring an experienced Full Stack Developer for our reputed client in Qatar.
Job Requirements:
3–4 years of relevant experience in Full Stack Development.
Strong hands-on experience with React.js.
How to Apply:
Interested candidates can share their updated CV at:
📧 Shehnaaznur1@gmail.com
🌐 www.mas7i.com
Subject: Application – Full Stack Developer – Qatar
#Hiring #QatarJobs #FullStackDeveloper"""


def test_extracts_contact_role_location_from_linkedin_style_post():
    job = hp.extract_post(POST, url="https://www.linkedin.com/posts/shehnaaz-nur_hiring-activity-1", author="Shehnaaz Nur")
    assert job["contact_email"] == "shehnaaznur1@gmail.com"
    assert job["company_website"] == "https://www.mas7i.com"
    assert "FULL STACK DEVELOPER" in job["title"].upper()
    assert job["location"] == "Qatar"
    assert job["company"].startswith("MAS7i HR Consultancy")
    assert job["country"] == "QA"


def test_post_without_contact_or_not_hiring_skipped():
    assert hp.extract_post("We are hiring a React developer in Doha. Apply on our website soon please.") is None
    assert hp.extract_post("Great talk today about React performance and testing, thanks all!! " * 2) is None


def test_phone_and_whatsapp():
    t = "Urgently hiring Accountant in Dubai. Send your CV on WhatsApp +971 50 123 4567 today. Immediate joiners."
    job = hp.extract_post(t)
    assert job and job["contact_phone"] and job["contact_whatsapp"]


def test_linkedin_queries_use_profile_roles_and_countries():
    qs = hp.linkedin_queries(["Full Stack Developer", "React Developer"], ["Qatar", "Germany"])
    assert qs[0].startswith('site:linkedin.com/posts "hiring" "Full Stack Developer"')
    assert any('"Germany"' in q for q in qs)


def test_from_linkedin_uses_snippet_when_login_wall(monkeypatch):
    monkeypatch.setattr(hp, "web_search", lambda q, n: [{
        "url": "https://www.linkedin.com/posts/shehnaaz-nur_hiring-activity-123?utm=x",
        "title": "WE ARE HIRING – FULL STACK DEVELOPER", "snippet": POST}])
    monkeypatch.setattr(hp, "_get", lambda *a, **k: "<html>authwall</html>")
    monkeypatch.setattr(hp.time, "sleep", lambda s: None)
    jobs = hp.from_linkedin(["Full Stack Developer"], ["Qatar"], ["react"], max_q=1)
    assert len(jobs) == 1 and jobs[0]["contact_email"] == "shehnaaznur1@gmail.com"
    assert jobs[0]["url"] == "https://www.linkedin.com/posts/shehnaaz-nur_hiring-activity-123"


def test_telegram_channel_preview(monkeypatch):
    page = ('<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" '
            'data-post="gulfjobs/55"><div class="tgme_widget_message_text js-message_text" dir="auto">'
            'We are hiring React Developer<br/>Location: Doha<br/>Send CV to jobs@acme.qa</div></div></div>')
    monkeypatch.setattr(hp, "_get", lambda *a, **k: page)
    monkeypatch.setattr(hp.time, "sleep", lambda s: None)
    jobs = hp.from_telegram(["gulfjobs"], ["react"])
    assert jobs[0]["url"] == "https://t.me/gulfjobs/55" and jobs[0]["contact_email"] == "jobs@acme.qa"


def test_mastodon_hashtag(monkeypatch):
    status = [{"url": "https://mastodon.social/@a/1", "content": "<p>We're hiring a React developer (remote). Email cv@startup.io</p>",
               "account": {"display_name": "Startup"}, "created_at": "2026-12-04T10:00:00Z"}]
    monkeypatch.setattr(hp, "_get_json", lambda url, **k: status if "tag/hiring" in url else [])
    jobs = hp.from_mastodon(["react"], instances=("mastodon.social",), tags=("hiring",))
    assert jobs[0]["contact_email"] == "cv@startup.io" and jobs[0]["published_date"] == "2026-12-04"


def test_bing_parser(monkeypatch):
    page = ('<li class="b_algo"><h2><a href="https://www.linkedin.com/posts/x_hiring-1">We are hiring</a></h2>'
            '<div><p>Send CV to a@b.com</p></div></li>')
    monkeypatch.setattr(hp, "_get", lambda *a, **k: page)
    rows = hp._bing("q", 5)
    assert rows[0]["url"] == "https://www.linkedin.com/posts/x_hiring-1" and "a@b.com" in rows[0]["snippet"]
