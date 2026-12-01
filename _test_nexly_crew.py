"""Test fallback path of nexly_crew without crewai installed."""
import nexly_crew

out = nexly_crew.run_lead_crew([{"business_name": "Acme Coffee"}])
print(out)
assert out[0]["business_name"] == "Acme Coffee"
assert "pitch" in out[0] and out[0]["pitch"]
print("FALLBACK_OK")
cfg = nexly_crew.load_config()
assert cfg.get("agents", {}).get("copywriter", {}).get("role") == "Outreach Copywriter"
print("CONFIG_OK")
