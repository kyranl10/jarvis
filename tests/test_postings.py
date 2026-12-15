from jarvis import postings as po


def test_kind_and_apply_mode():
    assert po.apply_mode("https://job-boards.greenhouse.io/acme/jobs/1") == "cloud"
    assert po.apply_mode("https://acme.wd1.myworkdayjobs.com/x/job/y/z") == "laptop"
    assert po.apply_mode("https://www.linkedin.com/jobs/view/123456789") == "link"
    assert po.kind("https://jobs.postholdings.com/jobs/39005?icims=1&lang=en-us") == "icims"
    assert po.kind("https://careers-crocsinc.jobs.hr.cloud.sap/job/x/1/?ats=successfactors") == "successfactors"


def test_plain_handles_double_escaped_html():
    assert po.plain("&lt;p&gt;Python &amp;amp; SQL&lt;/p&gt;&lt;ul&gt;&lt;li&gt;R&lt;/li&gt;&lt;/ul&gt;") == "Python & SQL\n- R"


def test_cover_letter():
    assert po.cover_letter({"questions": [{"label": "Cover Letter", "required": True}]}) == "required"
    assert po.cover_letter({"questions": [{"label": "Cover Letter", "required": False}]}) == "optional"
    assert po.cover_letter({"text": "Please attach a cover letter."}) == "mentioned"
    assert po.cover_letter({"text": "Python"}) is None


def test_linkedin_external_apply_link(monkeypatch):
    page = ('<h2 class="top-card-layout__title">Data Intern</h2><code id="applyUrl" style="display: none">'
            '<!--"https://www.linkedin.com/jobs/view/externalApply/1?url=https%3A%2F%2Fjobs%2Elever%2Eco%2Facme%2F'
            '3cdb9dc4-7bbf-4bb7-a04b-e2636404abfd&amp;urlHash=x"--></code>'
            '<div class="show-more-less-html__markup show-more-less-html__markup--clamp">Python and SQL</div>')
    monkeypatch.setattr(po, "_get", lambda url, **kw: type("R", (), {"text": page})())
    got = po.read("https://www.linkedin.com/jobs/view/4012345678")
    assert got["text"] == "Python and SQL" and got["apply"] == "cloud"
    assert got["apply_url"] == "https://jobs.lever.co/acme/3cdb9dc4-7bbf-4bb7-a04b-e2636404abfd"
