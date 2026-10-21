import os
import requests

os.makedirs("cache_rcaeval", exist_ok=True)

additional_cases = [
    "re2ob_currencyservice_cpu_1",
    "re2ob_currencyservice_delay_1",
    "re2ob_currencyservice_loss_1",
    "re2ob_emailservice_cpu_1",
    "re2ob_emailservice_mem_1",
    "re2ob_emailservice_disk_1",
    "re2ob_recommendationservice_cpu_1",
    "re2ob_recommendationservice_mem_1"
]

session = requests.Session()
adapter = requests.adapters.HTTPAdapter(max_retries=3)
session.mount('https://', adapter)

for cid in additional_cases:
    m_path = f"cache_rcaeval/{cid}_metrics.parquet"
    l_path = f"cache_rcaeval/{cid}_logs.parquet"

    if not os.path.exists(m_path) or os.path.getsize(m_path) == 0:
        url = f"https://huggingface.co/datasets/phamquiluan/RCAEval/resolve/main/{cid}/metrics.parquet"
        print(f"Fetching {cid} metrics...", flush=True)
        r = session.get(url, timeout=30)
        with open(m_path, "wb") as fp:
            fp.write(r.content)

    if not os.path.exists(l_path) or os.path.getsize(l_path) == 0:
        url = f"https://huggingface.co/datasets/phamquiluan/RCAEval/resolve/main/{cid}/logs.parquet"
        print(f"Fetching {cid} logs...", flush=True)
        r = session.get(url, timeout=30)
        with open(l_path, "wb") as fp:
            fp.write(r.content)

print("Additional diverse cases cached successfully.", flush=True)
