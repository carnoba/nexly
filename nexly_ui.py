import streamlit as st
import pandas as pd
import asyncio
import nest_asyncio
import sqlite3
import os
import sys
import time
from datetime import datetime
from nexly_utils import get_db_connection, log_activity, resolve_db_path, generate_lead_tags, save_lead
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import imaplib
import email as imap_email
import random
import re

import db_setup

IS_CLOUD = os.path.exists("/mount/src") or bool(os.getenv("STREAMLIT_SHARING_MODE")) or os.name != "nt"

# --- DATABASE HELPERS ---
DB_PATH = resolve_db_path()
db_setup.setup_database(DB_PATH)

if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

nest_asyncio.apply()

def query_read(query, params=()):
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    try:
        df = pd.read_sql_query(query, conn, params=params)
        return df
    except Exception as e:
        # st.warning(f"DB Error: {e}")
        return pd.DataFrame()
    finally:
        conn.close()

def query_write(query, params=()):
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    try:
        conn.execute(query, params)
        conn.commit()
        return True
    except Exception as e:
        st.error(f"Error saving to DB: {e}")
        return False
    finally:
        conn.close()

# --- OUTREACH HELPERS FROM ELITE BOT ---
def send_email(smtp_host, smtp_port, sender_name, sender_email, app_password, to_email, subject, body):
    msg = MIMEMultipart()
    safe_subject = str(subject).replace('\n', ' ').replace('\r', '').strip()
    safe_sender_name = str(sender_name).replace('\n', ' ').replace('\r', '').strip()
    msg['From'] = f"{safe_sender_name} <{sender_email}>"
    msg['To'] = to_email
    msg['Subject'] = safe_subject
    msg.attach(MIMEText(body, 'plain'))
    try:
        server = smtplib.SMTP(smtp_host, smtp_port)
        server.starttls()
        server.login(sender_email, app_password)
        text = msg.as_string()
        server.sendmail(sender_email, to_email, text)
        server.quit()
        return True, ""
    except Exception as e:
        return False, str(e)

def apply_spintax_and_identity(text, acc_name):
    greetings = ["Hi", "Hello", "Hey", "Greetings"]
    closings = ["Best", "Regards", "Cheers", "Sincerely"]
    text = re.sub(r'(?i)\bHi\b', random.choice(greetings), text, count=1)
    if re.search(r'(?i)\bBest,\n[^\n]+', text):
        text = re.sub(r'(?i)\bBest,\n[^\n]+', f"{random.choice(closings)},\n{acc_name}", text)
    elif re.search(r'(?i)\bBest,\n?$', text):
        text = re.sub(r'(?i)\bBest,\n?$', f"{random.choice(closings)},\n{acc_name}", text)
    pattern = re.compile(r'\{([^{}]+)\}')
    while True:
        match = pattern.search(text)
        if not match: break
        options = match.group(1).split('|')
        text = text[:match.start()] + random.choice(options) + text[match.end():]
    return text

def fill_placeholders(text, name, company, city, niche, email):
    if not text: return ""
    return text.replace("{{Name}}", str(name)).replace("{{Company}}", str(company))\
               .replace("{{City}}", str(city)).replace("{{Niche}}", str(niche)).replace("{{Email}}", str(email))

def match_niche_profile(lead, campaign_niche=""):
    try:
        profiles = query_read("SELECT ProfileType, TargetKeywords FROM niche_scripts WHERE ProfileType != 'General'")
        if isinstance(lead, dict):
            fields = [
                lead.get("business_name", ""),
                lead.get("email", ""),
                lead.get("website", ""),
                lead.get("tags", ""),
                lead.get("niche", ""),
                lead.get("industry", ""),
                campaign_niche,
            ]
        else:
            fields = [str(lead or ""), str(campaign_niche or "")]
        combined_text = " ".join(str(field or "") for field in fields).lower()
        for _, profile in profiles.iterrows():
            p_type, keywords = profile["ProfileType"], profile["TargetKeywords"]
            if not keywords:
                continue
            for keyword in [k.strip().lower() for k in str(keywords).split(",") if k.strip()]:
                if keyword in combined_text:
                    return p_type
        return "General"
    except Exception:
        return "General"

def get_script_for_step(profile_type, step):
    try:
        if step == 1:
            cols = ['Step1_Subj1', 'Step1_Body1', 'Step1_Subj2', 'Step1_Body2', 'Step1_Subj3', 'Step1_Body3', 'Step1_Subj4', 'Step1_Body4', 'Step1_Subj5', 'Step1_Body5']

            def extract_pairs(df):
                pairs = []
                if df is None or df.empty:
                    return pairs
                for _, row in df.iterrows():
                    for i in range(5):
                        s, b = row.iloc[i * 2], row.iloc[i * 2 + 1]
                        if str(s or "").strip() and str(b or "").strip():
                            pairs.append((str(s), str(b)))
                return pairs

            res = query_read(f"SELECT {', '.join(cols)} FROM niche_scripts WHERE ProfileType = ?", (profile_type,))
            valid_pairs = extract_pairs(res)
            if not valid_pairs:
                res = query_read(f"SELECT {', '.join(cols)} FROM niche_scripts WHERE ProfileType = 'General'")
                valid_pairs = extract_pairs(res)
            if not valid_pairs:
                res = query_read(f"SELECT {', '.join(cols)} FROM niche_scripts ORDER BY CASE WHEN ProfileType='General' THEN 0 ELSE 1 END, id")
                valid_pairs = extract_pairs(res)
            if valid_pairs:
                return random.choice(valid_pairs)
            return ("", "")
        else:
            col_subj, col_body = f"Step{step}_Subj", f"Step{step}_Body"
            for ptype in (profile_type, "General"):
                res = query_read(f"SELECT {col_subj}, {col_body} FROM niche_scripts WHERE ProfileType = ?", (ptype,))
                if not res.empty and str(res.iloc[0, 0] or "").strip() and str(res.iloc[0, 1] or "").strip():
                    return str(res.iloc[0, 0]), str(res.iloc[0, 1])
            res = query_read(f"SELECT {col_subj}, {col_body} FROM niche_scripts ORDER BY CASE WHEN ProfileType='General' THEN 0 ELSE 1 END, id")
            for _, row in res.iterrows():
                if str(row.iloc[0] or "").strip() and str(row.iloc[1] or "").strip():
                    return str(row.iloc[0]), str(row.iloc[1])
            return ("", "")
    except Exception:
        return ("", "")

def sync_leads_to_csv(cid, folder_path, campaign_name):
    """Automatically backs up database leads to the selected folder."""
    if not folder_path or not os.path.exists(folder_path):
        return
    df = query_read("SELECT * FROM leads WHERE campaign_id = ?", (cid,))
    if not df.empty:
        safe_name = "".join([c for c in campaign_name if c.isalpha() or c.isdigit() or c==' ']).rstrip()
        file_path = os.path.join(folder_path, f"{safe_name}_Leads_Backup.csv")
        try:
            df.to_csv(file_path, index=False)
        except Exception:
            pass


def _norm_col(name):
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()


def _pick_col(cols, aliases):
    normed = {c: _norm_col(c) for c in cols}
    for alias in aliases:
        alias_norm = _norm_col(alias)
        for col, col_norm in normed.items():
            if col_norm == alias_norm or alias_norm in col_norm or col_norm in alias_norm:
                return col
    return None


def _detect_email_col(df, mapped):
    if mapped and mapped in df.columns:
        return mapped
    best_col, best_score = None, 0
    for col in df.columns:
        sample = df[col].dropna().astype(str).head(40).tolist()
        if not sample:
            continue
        score = sum(1 for value in sample if "@" in str(value))
        if score > best_score:
            best_col, best_score = col, score
    return best_col if best_score > 0 else mapped


def _infer_business_from_email(email):
    domain = str(email or "").split("@")[-1].lower().strip()
    domain = re.sub(r"\.(com|net|org|co|io|us|uk|ca|au|biz|info|app|dev)$", "", domain)
    name = re.sub(r"[^a-z0-9]+", " ", domain).strip().title()
    return name or "Imported Lead"


def import_leads_to_campaign(file, campaign_id, campaign_niche="", campaign_city=""):
    name = str(getattr(file, "name", "")).lower()
    try:
        file.seek(0)
    except Exception:
        pass
    try:
        if name.endswith(".csv"):
            df = pd.read_csv(file)
        elif name.endswith(".xlsx"):
            df = pd.read_excel(file, engine="openpyxl")
        elif name.endswith(".xls"):
            try:
                df = pd.read_excel(file, engine="openpyxl")
            except Exception:
                df = pd.read_excel(file)
        else:
            return 0, 0, ["Unsupported file type."]
    except Exception as exc:
        return 0, 0, [f"Could not read file: {exc}"]

    if df is None or df.empty:
        return 0, 0, ["Uploaded file is empty."]

    cols = list(df.columns)
    email_col = _detect_email_col(df, _pick_col(cols, ["email", "e-mail", "work email", "contact email", "mail"]))
    name_col = _pick_col(cols, ["business_name", "business name", "business", "company", "company name", "organization", "clinic", "name", "title"])
    website_col = _pick_col(cols, ["website", "url", "domain", "site", "web"])
    phone_col = _pick_col(cols, ["phone", "telephone", "mobile", "contact number", "contact", "number"])
    city_col = _pick_col(cols, ["city", "location", "address", "state", "region"])
    industry_col = _pick_col(cols, ["industry", "niche", "category", "tags", "keywords"])

    if not email_col:
        return 0, 0, ["No email column detected."]

    existing = query_read("SELECT LOWER(email) as email FROM leads WHERE campaign_id=?", (campaign_id,))
    existing_emails = set(existing["email"].dropna().astype(str).str.strip().str.lower().tolist()) if not existing.empty else set()

    imported, skipped = 0, 0
    errors = []
    for _, row in df.iterrows():
        raw_email = str(row.get(email_col, "") or "").strip().lower()
        if not raw_email or raw_email == "nan" or "@" not in raw_email:
            skipped += 1
            continue
        if raw_email in existing_emails:
            skipped += 1
            continue

        business = str(row.get(name_col, "") or "").strip() if name_col else ""
        if not business or business.lower() == "nan":
            business = _infer_business_from_email(raw_email)

        website = str(row.get(website_col, "") or "").strip() if website_col else ""
        phone = str(row.get(phone_col, "") or "").strip() if phone_col else ""
        city = str(row.get(city_col, "") or "").strip() if city_col else ""
        industry = str(row.get(industry_col, "") or "").strip() if industry_col else ""
        if website.lower() == "nan":
            website = ""
        if phone.lower() == "nan":
            phone = ""
        if city.lower() == "nan":
            city = ""
        if industry.lower() == "nan":
            industry = ""

        niche_val = industry or campaign_niche or "Imported"
        lead_data = {
            "campaign_id": campaign_id,
            "business_name": business,
            "email": raw_email,
            "phone": phone or "N/A",
            "website": website or "N/A",
            "niche": niche_val,
            "city": city or campaign_city or "",
            "status": "Found",
        }
        lead_data["tags"] = generate_lead_tags(lead_data, campaign_niche)
        if save_lead(lead_data):
            existing_emails.add(raw_email)
            imported += 1
        else:
            skipped += 1

    return imported, skipped, errors

# Page config is handled by streamlit_app.py.

st.markdown("""
<style>
    .stApp { background-color: #0A0C10; color: #E0E0E0; }
    .brand { font-size: 2.2rem; font-weight: 900; color: #1FDF64; border-bottom: 2px solid #1FDF64; padding-bottom: 10px; margin-bottom: 20px;}
    .terminal-box { 
        background: #000; border: 1px solid #1FDF64; border-radius: 8px; padding: 15px; 
        font-family: 'Courier New', monospace; height: 350px; overflow-y: auto; color: #1FDF64; font-size: 0.8rem;
    }
    .panel { background: rgba(255,255,255,0.03); border-radius: 10px; padding: 20px; border: 1px solid rgba(255,255,255,0.1); margin-bottom: 15px; }
    .btn-green { background-color: #1FDF64 !important; color: black !important; font-weight: bold; border-radius: 6px; }
    .sidebar .sidebar-content { background-color: #12151A; }
</style>
""", unsafe_allow_html=True)

# ==========================================
# SUPER ARCHITECTURE: SIDEBAR CAMPAIGN SELECTOR
# ==========================================
st.sidebar.markdown("<div class='brand'>NEXLY CORE</div>", unsafe_allow_html=True)
st.sidebar.write("Active Mission Control")

camp_df = query_read("SELECT * FROM campaigns ORDER BY id DESC")
cid = None
c_niche = "Default"
c_city = "New York"
c_folder = ""
c_name = ""

if not camp_df.empty:
    camp_names = camp_df['name'].tolist()
    camp_ids = dict(zip(camp_df['name'], camp_df['id']))

    if 'active_camp' not in st.session_state or st.session_state.active_camp not in camp_names:
        st.session_state.active_camp = camp_names[0]

    selected_campaign = st.sidebar.selectbox(
        "Connected Campaign",
        camp_names,
        index=camp_names.index(st.session_state.active_camp),
    )
    st.session_state.active_camp = selected_campaign

    active_camp_data = camp_df[camp_df['name'] == selected_campaign].iloc[0]
    cid = int(active_camp_data['id'])
    st.session_state.active_campaign_id = cid
    c_name = active_camp_data['name']
    c_folder = str(active_camp_data['folder_path'] or "")
    c_niche = str(active_camp_data['niche'] or "Business")
    c_city = str(active_camp_data.get('city', "New York"))

    st.sidebar.success("System Connected")
    if not IS_CLOUD:
        st.sidebar.caption(f"**Drive:** {c_folder}")
        if st.sidebar.button("Sync Data to Folder"):
            sync_leads_to_csv(cid, c_folder, c_name)
            st.sidebar.info("CSV Updated!")

    leads_csv_df = query_read("SELECT * FROM leads WHERE campaign_id=?", (cid,))
    leads_csv_data = leads_csv_df.to_csv(index=False).encode("utf-8") if not leads_csv_df.empty else b""
    safe_csv_name = "".join([c for c in c_name if c.isalnum() or c == " "]).strip().replace(" ", "_") or "campaign"
    st.sidebar.download_button(
        "Download Leads CSV",
        data=leads_csv_data,
        file_name=f"{safe_csv_name}_leads.csv",
        mime="text/csv",
        disabled=leads_csv_df.empty,
        use_container_width=True,
    )
else:
    st.sidebar.error("Disconnected. Create a Campaign!")

st.sidebar.divider()
total_leads = query_read("SELECT COUNT(*) as total FROM leads WHERE campaign_id=?", (cid,)).iloc[0,0] if cid else 0
st.sidebar.metric("Leads Acquired", total_leads)

# ==========================================
# MAIN DASHBOARD 
# ==========================================
t_camp, t_hunt, t_outreach, t_acc, t_set = st.tabs([
    "Campaign & Folders",
    "Target Acquisition (Hunt)",
    "Global Outreach",
    "Accounts",
    "Settings"
])

# ----------------- T1: CAMPAIGNS -----------------
with t_camp:
    c1, c2 = st.columns([1, 1.5])
    with c1:
        st.markdown("<div class='panel'>", unsafe_allow_html=True)
        st.subheader("Create New Mission Campaign")
        
        n_name = st.text_input("Campaign Name", placeholder="e.g. NYC Dentists 2026")
        n_niche = st.text_input("Industry / Niche", placeholder="e.g. Dentists")
        n_city = st.text_input("Target City", placeholder="e.g. New York")
        
        if IS_CLOUD:
            n_folder = "/tmp/exports"
            st.session_state.picked_folder = "/tmp/exports"
        else:
            st.write("**Export Folder**")
            if 'picked_folder' not in st.session_state:
                st.session_state.picked_folder = "./exports"
            n_folder = st.text_input("Export Path", value=st.session_state.picked_folder)

        if st.button("Save Campaign", type="primary", use_container_width=True):
            if n_name.strip():
                res = query_write(
                    "INSERT OR IGNORE INTO campaigns (name, folder_path, niche, city) VALUES (?,?,?,?)",
                    (n_name, n_folder, n_niche, n_city),
                )
                if res:
                    saved = query_read("SELECT id FROM campaigns WHERE name=?", (n_name,))
                    st.session_state.picked_folder = n_folder
                    st.session_state.active_camp = n_name
                    if not saved.empty:
                        st.session_state.active_campaign_id = int(saved.iloc[0, 0])
                    st.success("Campaign saved and selected.")
                    st.rerun()
            else:
                st.error("Campaign name cannot be empty.")
        st.markdown("</div>", unsafe_allow_html=True)
        
    with c2:
        if cid:
            uploaded = st.file_uploader("Upload Existing Leads (Excel / CSV)", type=["xlsx", "xls", "csv"], key=f"lead_upload_{cid}")
            if uploaded:
                upload_key = f"{cid}:{uploaded.name}:{uploaded.size}"
                if st.session_state.get("last_lead_upload_key") != upload_key:
                    imported, skipped, errors = import_leads_to_campaign(uploaded, cid, c_niche, c_city)
                    st.session_state["last_lead_upload_key"] = upload_key
                    if imported:
                        st.success(f"Imported {imported} leads. Skipped {skipped} rows.")
                    else:
                        st.warning(f"No leads imported. Skipped {skipped} rows.")
                    for err in errors:
                        st.error(err)
                    if imported:
                        st.rerun()

            st.subheader(f"Live Data: {c_name}")
            df_leads = query_read("SELECT business_name, email, phone, status, linkedin_url FROM leads WHERE campaign_id=? ORDER BY id DESC", (cid,))
            if not df_leads.empty:
                st.dataframe(df_leads, use_container_width=True, height=350)
            else:
                st.info("Folder is currently empty. Go to Target Acquisition to find leads.")

            export_df = query_read("SELECT * FROM leads WHERE campaign_id=?", (cid,))
            export_data = export_df.to_csv(index=False).encode("utf-8") if not export_df.empty else b""
            safe_csv_name = "".join([c for c in c_name if c.isalnum() or c == " "]).strip().replace(" ", "_") or "campaign"
            st.download_button(
                "Download Leads CSV",
                data=export_data,
                file_name=f"{safe_csv_name}_leads.csv",
                mime="text/csv",
                disabled=export_df.empty,
                use_container_width=True,
            )

# ----------------- T2: HUNTING -----------------
with t_hunt:
    if not cid:
        st.warning("Please connect to a Campaign in the Sidebar first.")
    else:
        watch_slot = st.empty()
        h1, h2 = st.columns([1, 2])
        with h1:
            st.markdown("<div class='panel'>", unsafe_allow_html=True)
            st.subheader("Radar Configuration")
            h_niche = st.text_input("Refine Niche", value=c_niche)
            h_city = st.text_input("Refine City", value=c_city)
            h_limit = st.slider("Target Quota", 1, 500, 10)
            
            st.write("**Data Requirements**")
            f_email = st.checkbox("Require Email", value=True)
            f_phone = st.checkbox("Require Phone", value=False)
            f_li = st.checkbox("Require LinkedIn", value=False)
            
            d_view = st.toggle("Watch Live Engine (Direct View Mode)", value=False)
            if d_view:
                watch_slot.caption("Live engine preview appears above while the hunt runs.")
            
            if st.button("Initiate Hunt", type="primary", use_container_width=True):
                st.session_state.is_hunting = True
                log_activity("Hunter", "Start", f"Hunting {h_limit} {h_niche}s in {h_city}...")

                try:
                    from nexly_hunter import NexlyHunter
                except Exception as exc:
                    log_activity("Hunter", "Import Error", str(exc), "Error")
                    NexlyHunter = None

                if NexlyHunter:
                    hunter = NexlyHunter(headless=not d_view, config={
                        "emails": f_email, 
                        "phones": f_phone, 
                        "linkedin": f_li
                    })

                    def on_frame(frame):
                        if d_view:
                            watch_slot.image(frame, caption="Live engine preview", use_container_width=True)

                    async def do_hunt():
                        found = 0
                        try:
                            await hunter.start()
                            pb = st.progress(0, "Warming up...")

                            def on_update(prog):
                                pb.progress(min(prog, 1.0), text=f"Acquired: {int(prog*h_limit)} / {h_limit}")
                                sync_leads_to_csv(cid, c_folder, c_name)

                            found = await hunter.hunt(
                                h_niche,
                                h_city,
                                h_limit,
                                cid,
                                on_update,
                                screenshot_callback=on_frame if d_view else None,
                            )
                        except Exception as exc:
                            log_activity("Hunter", "Fatal Error", str(exc), "Error")
                        finally:
                            await hunter.stop()
                        return found

                    found = asyncio.run(do_hunt())
                    if found:
                        st.success(f"Radar Search Completed. {found} leads saved to DB and folder.")
                    else:
                        st.warning("Hunt completed with 0 leads. Review the Hunter logs for details.")
                    time.sleep(1.5)
                    st.rerun()
                else:
                    st.error("NexlyHunter core is missing or broken.")
            st.markdown("</div>", unsafe_allow_html=True)
            
        with h2:
            st.subheader("Console Output")
            logs = query_read("SELECT timestamp, module, action, details FROM activity_logs ORDER BY id DESC LIMIT 25")
            log_str = ""
            if not logs.empty:
                for _, r in logs.iterrows():
                    ts = r['timestamp'].split(' ')[1] if ' ' in r['timestamp'] else r['timestamp']
                    log_str += f"[{ts}] [{r['module']}] {r['action']}: {r['details']}\n"
            st.markdown(f"<pre class='terminal-box'>{log_str}</pre>", unsafe_allow_html=True)

# ----------------- T3: OUTREACH -----------------
with t_outreach:
    if not cid:
        st.warning("Connect to Campaign from Sidebar.")
    else:
        o1, o2 = st.columns([1, 1.5])
        with o1:
            st.markdown("<div class='panel'>", unsafe_allow_html=True)
            st.subheader("Elite Outreach Engine")
            
            accs = query_read("SELECT id, name, email, password, bounces FROM accounts WHERE is_selected=1")
            uncontacted = query_read("SELECT id, business_name, email, niche, city, tags, website FROM leads WHERE campaign_id=? AND status='Found'", (cid,))
            
            if accs.empty:
                st.error("No active/selected sender accounts! Go to Accounts tab.")
            elif uncontacted.empty:
                st.info(f"No leads waiting for Step 1 in **{c_name}**.")
            else:
                st.write(f"Targets waiting: **{len(uncontacted)}**")
                script_rows = query_read("SELECT Step1_Subj1,Step1_Body1,Step1_Subj2,Step1_Body2,Step1_Subj3,Step1_Body3,Step1_Subj4,Step1_Body4,Step1_Subj5,Step1_Body5 FROM niche_scripts")
                active_step1 = 0
                if not script_rows.empty:
                    for _, srow in script_rows.iterrows():
                        for i in range(5):
                            if str(srow.iloc[i * 2] or "").strip() and str(srow.iloc[i * 2 + 1] or "").strip():
                                active_step1 += 1
                if active_step1 > 0:
                    st.success(f"Active Step 1 variations: {active_step1}")
                else:
                    st.warning("Active Step 1 variations: 0. Add scripts in Settings before launching outreach.")

                daily_limit = st.number_input("Sends per Account", 1, 500, 50)
                min_delay = st.number_input("Min Delay (sec)", 0, 60, 5)
                max_delay = st.number_input("Max Delay (sec)", 1, 120, 15)

                if st.button("Initiate Blast Sequence", type="primary", use_container_width=True):
                    sent_count = 0
                    pb = st.progress(0, "Preparing...")
                    status_text = st.empty()
                    
                    active_acc_list = accs.to_dict('records')
                    account_sends = {acc['id']: 0 for acc in active_acc_list}
                    
                    for i, lead in uncontacted.iterrows():
                        lead_email = str(lead.get("email") or "").strip()
                        if not lead_email or "@" not in lead_email or lead_email.lower() == "n/a":
                            continue

                        # Find available account
                        available_accs = [a for a in active_acc_list if account_sends[a['id']] < daily_limit]
                        if not available_accs:
                            st.warning("All accounts reached daily limit!")
                            break

                        acc = available_accs[sent_count % len(available_accs)]
                        
                        # Match script
                        p_type = match_niche_profile(lead, c_niche)
                        subj_raw, body_raw = get_script_for_step(p_type, 1)

                        if not subj_raw or not body_raw:
                            subj_raw = "Quick question for {{Company}}"
                            body_raw = "Hi,\n\nI came across {{Company}} in {{City}} and wanted to connect regarding {{Niche}}.\n\nBest regards"
                            
                        # Personalize
                        subj = fill_placeholders(subj_raw, lead['business_name'], lead['business_name'], lead['city'] or c_city, lead['niche'] or c_niche, lead_email)
                        body = fill_placeholders(body_raw, lead['business_name'], lead['business_name'], lead['city'] or c_city, lead['niche'] or c_niche, lead_email)

                        # Spintax
                        subj_final = apply_spintax_and_identity(subj, acc['name'])
                        body_final = apply_spintax_and_identity(body, acc['name'])

                        status_text.text(f"Sending via {acc['email']} to {lead_email}...")

                        # Simulate Gmail SMTP (User must use App Password)
                        success, err = send_email("smtp.gmail.com", 587, acc['name'], acc['email'], acc['password'], lead_email, subj_final, body_final)

                        if success:
                            sent_count += 1
                            account_sends[acc['id']] += 1
                            query_write("UPDATE leads SET status='Contacted', sender_email=?, last_contacted=CURRENT_TIMESTAMP, step=1 WHERE id=?", (acc['email'], lead['id']))
                            pb.progress((i+1)/len(uncontacted), f"Sent {sent_count} emails...")
                            time.sleep(random.randint(min_delay, max_delay))
                        else:
                            query_write("UPDATE accounts SET bounces = bounces + 1 WHERE id=?", (acc['id'],))
                            log_activity("Outreach", "Error", f"Failed to {lead_email}: {err}")
                    
                    st.success(f"Sequence complete! Sent {sent_count} emails.")
                    sync_leads_to_csv(cid, c_folder, c_name)
                    time.sleep(2)
                    st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)
            
        with o2:
            st.subheader("Campaign Delivery Metrics")
            st.write("Current Campaign: **" + c_name + "**")
            stats = query_read("SELECT status, COUNT(*) as c FROM leads WHERE campaign_id=? GROUP BY status", (cid,))
            if not stats.empty:
                st.dataframe(stats, hide_index=True, use_container_width=True)
            else:
                st.info("No data yet.")

# ----------------- T4: ACCOUNTS -----------------
with t_acc:
    a1, a2 = st.columns([1, 2])
    with a1:
        st.markdown("<div class='panel'>", unsafe_allow_html=True)
        st.subheader("Add Sender Account")
        with st.form("acc_form", clear_on_submit=True):
            a_name = st.text_input("Sender Name (Display)", placeholder="Hassan")
            a_email = st.text_input("Gmail Address")
            a_pass = st.text_input("App Password", type="password")
            if st.form_submit_button("Link Account", use_container_width=True):
                if a_name and a_email and a_pass:
                    res = query_write("INSERT OR IGNORE INTO accounts (name, email, password, is_selected) VALUES (?,?,?,1)", (a_name, a_email, a_pass))
                    if res:
                        st.success("Account Linked!")
                        time.sleep(1)
                        st.rerun()
                else:
                    st.error("Please fill all fields.")
        st.markdown("</div>", unsafe_allow_html=True)
    with a2:
        st.subheader("Accounts Pipeline")
        alists = query_read("SELECT id, name, email, bounces, is_selected FROM accounts")
        if not alists.empty:
            for _, r in alists.iterrows():
                col_info, col_sel, col_del = st.columns([3, 1, 1])
                health = "Healthy" if r['bounces'] < 5 else f"At Risk ({r['bounces']} Bounces)"
                col_info.write(f"**{r['name']}** ({r['email']})\n{health}")
                
                is_selected = col_sel.checkbox("Use", value=bool(r['is_selected']), key=f"sel_{r['id']}")
                if is_selected != bool(r['is_selected']):
                    query_write("UPDATE accounts SET is_selected=? WHERE id=?", (int(is_selected), r['id']))
                    st.rerun()
                    
                if col_del.button("", key=f"rm_{r['id']}"):
                    query_write("DELETE FROM accounts WHERE id=?", (r['id'],))
                    st.rerun()
        else:
            st.info("No accounts connected.")

# ----------------- T5: SETTINGS (SMART SCRIPT MANAGER) -----------------
with t_set:
    st.header("Smart Script & Niche Manager")
    if st.session_state.get("script_save_msg"):
        st.success(st.session_state.pop("script_save_msg"))

    with st.expander("Dynamic Tags Guide"):
        st.info("Use these in Scripts: `{{Name}}, {{Email}}, {{Company}}, {{City}}, {{Niche}}`")

    profiles = query_read("SELECT * FROM niche_scripts")
    if not profiles.empty:
        p_options = {r['ProfileType']: r['ProfileTitle'] for _, r in profiles.iterrows()}
        sel_ptype = st.selectbox("Select Profile Editor:", list(p_options.keys()), format_func=lambda x: p_options[x])
        p_data = profiles[profiles['ProfileType'] == sel_ptype].iloc[0]

        with st.form(f"f_profile_{sel_ptype}"):
            st.subheader(f"Editing: {p_data['ProfileTitle']}")
            new_title = st.text_input("Title", p_data['ProfileTitle'], disabled=(sel_ptype=='General'))
            new_keys = st.text_input("Target Keywords", p_data['TargetKeywords'] or "", disabled=(sel_ptype=='General'))
            
            st.write("#### Step 1 Variations (Shuffle Mode)")
            active_profile_step1 = sum(
                1
                for i in range(1, 6)
                if str(p_data.get(f"Step1_Subj{i}", "") or "").strip()
                and str(p_data.get(f"Step1_Body{i}", "") or "").strip()
            )
            st.info(f"Active Step 1 variations in this profile: {active_profile_step1}")
            c1, c2 = st.columns(2)
            with c1:
                v1_s = st.text_input("V1 Subj", p_data['Step1_Subj1'] or "")
                v1_b = st.text_area("V1 Body", p_data['Step1_Body1'] or "", height=100)
                v3_s = st.text_input("V3 Subj", p_data['Step1_Subj3'] or "")
                v3_b = st.text_area("V3 Body", p_data['Step1_Body3'] or "", height=100)
                v5_s = st.text_input("V5 Subj", p_data['Step1_Subj5'] or "")
                v5_b = st.text_area("V5 Body", p_data['Step1_Body5'] or "", height=100)
            with c2:
                v2_s = st.text_input("V2 Subj", p_data['Step1_Subj2'] or "")
                v2_b = st.text_area("V2 Body", p_data['Step1_Body2'] or "", height=100)
                v4_s = st.text_input("V4 Subj", p_data['Step1_Subj4'] or "")
                v4_b = st.text_area("V4 Body", p_data['Step1_Body4'] or "", height=100)
                
            st.write("#### Auto-Followups (Sequence)")
            f1, f2 = st.columns(2)
            with f1:
                s2_s = st.text_input("Step 2 Subj", p_data['Step2_Subj'] or "")
                s2_b = st.text_area("Step 2 Body", p_data['Step2_Body'] or "", height=100)
            with f2:
                s3_s = st.text_input("Step 3 Subj", p_data['Step3_Subj'] or "")
                s3_b = st.text_area("Step 3 Body", p_data['Step3_Body'] or "", height=100)
            
            f3, f4 = st.columns(2)
            with f3:
                s4_s = st.text_input("Step 4 Subj", p_data['Step4_Subj'] or "")
                s4_b = st.text_area("Step 4 Body", p_data['Step4_Body'] or "", height=100)
            with f4:
                s5_s = st.text_input("Step 5 Subj", p_data['Step5_Subj'] or "")
                s5_b = st.text_area("Step 5 Body", p_data['Step5_Body'] or "", height=100)

            if st.form_submit_button("Update Profile"):
                query_write("""UPDATE niche_scripts SET 
                    ProfileTitle=?, TargetKeywords=?, 
                    Step1_Subj1=?, Step1_Body1=?, Step1_Subj2=?, Step1_Body2=?, Step1_Subj3=?, Step1_Body3=?, Step1_Subj4=?, Step1_Body4=?, Step1_Subj5=?, Step1_Body5=?,
                    Step2_Subj=?, Step2_Body=?, Step3_Subj=?, Step3_Body=?,
                    Step4_Subj=?, Step4_Body=?, Step5_Subj=?, Step5_Body=?
                    WHERE ProfileType=?""", 
                    (new_title, new_keys, v1_s, v1_b, v2_s, v2_b, v3_s, v3_b, v4_s, v4_b, v5_s, v5_b, s2_s, s2_b, s3_s, s3_b, s4_s, s4_b, s5_s, s5_b, sel_ptype))
                saved_count = sum(
                    1
                    for subj, body in [(v1_s, v1_b), (v2_s, v2_b), (v3_s, v3_b), (v4_s, v4_b), (v5_s, v5_b)]
                    if str(subj or "").strip() and str(body or "").strip()
                )
                st.session_state["script_save_msg"] = f"Profile updated. Active Step 1 variations saved: {saved_count}."
                st.rerun()
    else:
        st.info("Profiles missing in niche_scripts table.")
