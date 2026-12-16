import os
import json
import time
import psycopg2
from dotenv import load_dotenv
from pydantic import BaseModel
from google import genai
from google.genai.errors import APIError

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


conn = psycopg2.connect(
    host="localhost",
    port=4000,
    dbname=os.getenv("POSTGRES_DESTINATION_DB_NAME", "postgres"),
    user=os.getenv("POSTGRES_DESTINATION_USER", "postgres"),
    password=os.getenv("POSTGRES_DESTINATION_PASSWORD", "posgresadmin"),
)
cursor = conn.cursor()

cursor.execute("""
    CREATE TABLE IF NOT EXISTS silver_destinations_enriched (
        raw_destination TEXT PRIMARY KEY,
        is_valid_port BOOLEAN,
        standardized_port_name TEXT,
        un_locode TEXT,
        country TEXT,
        category TEXT,
        enriched_at TIMESTAMP DEFAULT NOW()
    );
""")
conn.commit()

api_key = os.getenv("GEMINI_API_KEY", "").strip()
client = genai.Client(api_key=api_key)

batch_num = 0
while True:
    cursor.execute("""
        SELECT DISTINCT TRIM(s.destination) AS dest
        FROM silver_destinations s
        LEFT JOIN silver_destinations_enriched e
          ON TRIM(s.destination) = e.raw_destination
        WHERE s.destination IS NOT NULL
          AND TRIM(s.destination) <> ''
          AND e.raw_destination IS NULL
        LIMIT 50;
    """)
    raw_destinations = [row[0] for row in cursor.fetchall()]

    if not raw_destinations:
        print("✅ All 3,592 distinct destinations are now enriched!")
        break

    batch_num += 1
    print(f"📦 Batch {batch_num}: Enriching {len(raw_destinations)} destinations...")

    prompt = f"""
You are a maritime AIS data specialist. Clean and classify each raw vessel destination string below:
1. 5-letter UN/LOCODEs (e.g., 'FITKU' -> Turku, Finland; 'NOBGO' -> Bergen, Norway; 'USCIR' -> Circle, United States) are VALID ports—decode them into standardized_port_name, un_locode, and country.
2. Multi-hop routes separated by '>' or '-' (e.g., 'USCIR>USCEN>USCIR') are VALID—extract the FINAL destination port.
3. Offshore oil/gas fields or anchorages (e.g., 'JOHAN CASTBERG', 'SINGAPORE AEBB') are VALID—map to the nearest port/field and set category='offshore_or_anchorage'.
4. Transponder test noise ('TEST HARBOR'), gibberish ('KUTJEBEF.'), vessel names/websites ('FEESTJEAANBOORD.NL'), or generic statuses ('HOME', 'FISHING') are INVALID (is_valid_port=false, null for port fields).

Raw destinations:
{json.dumps(raw_destinations)}
"""

    success = False
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config={
                    "response_mime_type": "application/json",
                    "response_schema": EnrichmentBatch,
                },
            )
            enriched = json.loads(response.text)["results"]

            for item in enriched:
                cursor.execute(
                    """
                    INSERT INTO silver_destinations_enriched
                        (raw_destination, is_valid_port, standardized_port_name, un_locode, country, category)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (raw_destination) DO NOTHING;
                """,
                    (
                        item["raw_destination"],
                        item["is_valid_port"],
                        item["standardized_port_name"],
                        item["un_locode"],
                        item["country"],
                        item["category"],
                    ),
                )
            conn.commit()
            print(f"   ✅ Saved {len(enriched)} rows. Sleeping 4s...")
            time.sleep(4)
            success = True
            break

        except APIError as e:
            if e.code == 503 and attempt < 2:
                wait = 5 * (2**attempt)
                print(f"   ⏳ Server busy (503). Retrying in {wait}s...")
                time.sleep(wait)
            else:
                print(
                    f"⚠️ Stopping cleanly ({e.code}: {e.message}). Progress saved in Postgres!"
                )
                break

    if not success:
        break

cursor.close()
conn.close()
