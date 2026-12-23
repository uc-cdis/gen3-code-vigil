"""High-throughput mock upstream FHIR server with lazy patient generation and pagination.

Patients are generated on-demand per request using arithmetic — no memory is allocated
at startup. TOTAL_PATIENTS can be set to any value (e.g. 5_000_000) without cost.

gen3-fhir-proxy sends every search and read as POST /Patient/_search with a form body
(_security, plus _id for a read); GET /Patient and GET /Patient/{id} are kept for direct use.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlparse

TOTAL_PATIENTS = int(os.getenv("TOTAL_PATIENTS", "5000000"))
MAX_PAGE_SIZE = int(os.getenv("MAX_PAGE_SIZE", "1000"))

_GENDERS = ["male", "female"]
_RACES = [
    {"code": "2106-3", "display": "White"},
    {"code": "2054-5", "display": "Black or African American"},
    {"code": "2028-9", "display": "Asian"},
    {"code": "1002-5", "display": "American Indian or Alaska Native"},
    {"code": "2076-8", "display": "Native Hawaiian or Other Pacific Islander"},
]


def _generate_patient(i: int) -> dict:
    """Generate US Core v6.1.0 compliant patient i deterministically (1-indexed)."""
    gender = _GENDERS[i % len(_GENDERS)]
    race_info = _RACES[i % len(_RACES)]
    return {
        "resourceType": "Patient",
        "id": f"patient-{i}",
        "meta": {
            "profile": [
                "http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient"
            ],
            "security": [{"code": "/fhir/Patient"}],
        },
        "extension": [
            {
                "url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-race",
                "extension": [
                    {
                        "url": "ombCategory",
                        "valueCoding": {
                            "system": "urn:oid:2.16.840.1.113883.6.238",
                            "code": race_info["code"],
                            "display": race_info["display"],
                        },
                    },
                    {"url": "text", "valueString": race_info["display"]},
                ],
            },
            {
                "url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-ethnicity",
                "extension": [
                    {
                        "url": "ombCategory",
                        "valueCoding": {
                            "system": "urn:oid:2.16.840.1.113883.6.238",
                            "code": "2186-5",
                            "display": "Not Hispanic or Latino",
                        },
                    },
                    {"url": "text", "valueString": "Not Hispanic or Latino"},
                ],
            },
        ],
        "identifier": [
            {
                "use": "usual",
                "type": {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/v2-0203",
                            "code": "MR",
                            "display": "Medical Record Number",
                        }
                    ]
                },
                "system": "http://hospital.smarthealthit.org",
                "value": f"MRN-{10000 + i}",
            }
        ],
        "active": True,
        "name": [
            {
                "use": "official",
                "family": f"Doe{i}",
                "given": [f"TestUser{i}"],
            }
        ],
        "telecom": [
            {"system": "phone", "value": f"555-{i % 10000:04d}", "use": "home"},
            {"system": "email", "value": f"user{i}@example.com"},
        ],
        "gender": gender,
        "birthDate": f"{1950 + (i % 50):04d}-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}",
        "address": [
            {
                "use": "home",
                "line": [f"{i} Main Street"],
                "city": "Chicago",
                "state": "IL",
                "postalCode": "60601",
                "country": "US",
            }
        ],
        "communication": [
            {
                "language": {
                    "coding": [
                        {
                            "system": "urn:ietf:bcp:47",
                            "code": "en",
                            "display": "English",
                        }
                    ]
                }
            }
        ],
    }


CAPABILITY_STATEMENT = {
    "resourceType": "CapabilityStatement",
    "status": "active",
    "date": "2026-01-01",
    "kind": "instance",
    "fhirVersion": "4.0.1",
    "format": ["application/fhir+json"],
    "rest": [
        {
            "mode": "server",
            "interaction": [{"code": "capabilities"}],
            "resource": [
                {
                    "type": "Patient",
                    "profile": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient",
                    "interaction": [{"code": "read"}, {"code": "search-type"}],
                    "searchParam": [
                        {"name": "_count", "type": "number"},
                        {"name": "_offset", "type": "number"},
                    ],
                }
            ],
        }
    ],
}


def _patient_index(patient_id: str):
    """Return i for an existing patient-<i>, else None."""
    try:
        index = int(patient_id.removeprefix("patient-"))
    except ValueError:
        return None
    return index if 1 <= index <= TOTAL_PATIENTS else None


def _search_patients(params: dict) -> dict:
    """Return the searchset Bundle for parse_qs-style params (_id, or _count/_offset)."""
    if "_id" in params:
        index = _patient_index(params["_id"][0])
        entries = [] if index is None else [{"resource": _generate_patient(index)}]
        return {
            "resourceType": "Bundle",
            "type": "searchset",
            "total": len(entries),
            "entry": entries,
        }

    try:
        count = min(int(params.get("_count", [20])[0]), MAX_PAGE_SIZE)
    except ValueError:
        count = 20
    try:
        offset = max(int(params.get("_offset", [0])[0]), 0)
    except ValueError:
        offset = 0

    # Clamp to available range
    start = min(offset, TOTAL_PATIENTS)
    actual_count = min(count, TOTAL_PATIENTS - start)

    entries = [
        {"resource": _generate_patient(start + j + 1)} for j in range(actual_count)
    ]
    return {
        "resourceType": "Bundle",
        "type": "searchset",
        "total": TOTAL_PATIENTS,
        "entry": entries,
    }


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/fhir+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _parsed_path(self):
        """Return (path without the /fhir-proxy prefix, parsed URL)."""
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path.startswith("/fhir-proxy"):
            path = path[len("/fhir-proxy") :]
        return path, parsed_url

    def do_GET(self):
        path, parsed_url = self._parsed_path()
        query_params = parse_qs(parsed_url.query)

        if path == "/metadata":
            self._send_json(CAPABILITY_STATEMENT)

        elif path in ["/Patient", "/Patient/"]:
            self._send_json(_search_patients(query_params))

        elif path.startswith("/Patient/"):
            patient_id = path.split("/Patient/")[1].rstrip("/")
            index = _patient_index(patient_id)
            if index is None:
                self.send_error(404, f"Patient {patient_id} Not Found")
                return
            self._send_json(_generate_patient(index))

        else:
            self.send_error(404, f"Not Found: {path}")

    def do_POST(self):
        # Read the whole body first, or the next request on this keep-alive connection breaks.
        content_length = int(self.headers.get("Content-Length", 0))
        form_params = parse_qs(self.rfile.read(content_length).decode("utf-8"))
        path, _ = self._parsed_path()

        if path == "/Patient/_search":
            self._send_json(_search_patients(form_params))
        else:
            self.send_error(404, f"Not Found: {path}")


if __name__ == "__main__":
    print(
        f"Stub configured for {TOTAL_PATIENTS:,} patients (lazy generation, max page {MAX_PAGE_SIZE})"
    )
    server = ThreadedHTTPServer(("0.0.0.0", 8080), StubHandler)
    print("Mock US Core v6.1 FHIR server running on http://0.0.0.0:8080")
    server.serve_forever()
