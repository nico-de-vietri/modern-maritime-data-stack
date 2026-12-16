import os
import json
import psycopg2
from dotenv import load_dotenv
from pydantic import BaseModel
from google import genai

# Automatically loads GEMINI_API_KEY and DB settings from your .env file
load_dotenv(override=True)


class PortEnrichment(BaseModel):
    raw_destination: str
    is_valid_port: bool
    standardized_port_name: str | None
    un_locode: str | None
    country: str | None
    category: str


class EnrichmentBatch(BaseModel):
    results: list[PortEnrichment]


# Connect to your Postgres container on localhost:4000
conn = psycopg2.connect(
    host="localhost",
    port=4000,
    dbname=os.getenv("POSTGRES_DESTINATION_DB_NAME", "postgres"),
    user=os.getenv("POSTGRES_DESTINATION_USER", "postgres"),
    password=os.getenv("POSTGRES_DESTINATION_PASSWORD", "posgresadmin"),
)
cursor = conn.cursor()

cursor.execute("""
    SELECT DISTINCT TRIM(destination) AS dest
    FROM silver_destinations
    WHERE destination IS NOT NULL AND TRIM(destination) <> ''
    LIMIT 20;
""")
raw_destinations = [row[0] for row in cursor.fetchall()]
print(
    f"📦 Fetched {len(raw_destinations)} real destinations from Postgres:\n{raw_destinations}\n"
)

# genai.Client() automatically reads GEMINI_API_KEY from the environment loaded by load_dotenv()
api_key = os.getenv("GEMINI_API_KEY", "").strip()
client = genai.Client(api_key=api_key)


prompt = f"""
You are a maritime AIS data specialist. Clean and classify each raw vessel destination string below.
- If it refers to a real port or city, set is_valid_port=true, provide standardized_port_name, 5-letter UN/LOCODE (if known), and country.
- If it is transponder test noise (e.g., 'TEST HARBOR'), gibberish (e.g., 'KUTJEBEF.'), or generic status (e.g., 'HOME', 'FISHING'), set is_valid_port=false and null for port fields.

Raw destinations:
{json.dumps(raw_destinations)}
"""

response = client.models.generate_content(
    model="gemini-3.5-flash-lite",
    contents=prompt,
    config={
        "response_mime_type": "application/json",
        "response_schema": EnrichmentBatch,
    },
)

enriched = json.loads(response.text)
for item in enriched["results"]:
    print(
        f"Raw: {item['raw_destination']:<18} | Valid: {str(item['is_valid_port']):<5} | Port: {str(item['standardized_port_name']):<18} | LOCODE: {str(item['un_locode']):<7} | Country: {item['country']}"
    )

cursor.close()
conn.close()
