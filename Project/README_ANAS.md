# BLACKOUT - Anas Faisal ka hissa (client + host setup + failure demo)

Sirf Python 3.8+ chahiye. Koi pip install nahi. Sirf raw `socket` use hua hai.

## Files
| File | Kaam |
|---|---|
| `config.py` | Teeno hosts ki IPs aur ports (127.0.0.1 kahin hardcode nahi) |
| `bop_common.py` | BOP message ka format (build/parse). Zainab ki spec se match karna zaroori |
| `client.py` | Asli client: GET, LIST, PIN, CHECK, STATS, BYE, shell, timing, CSV |
| `failure_demo.py` | R7 ka failure demo, logs/failure_demo.log mein evidence |
| `mock_proxy.py` | Nakli proxy, sirf practice/testing ke liye (asli proxy Batool ka hai) |
| `run_tests.py` | Client ke 33 self-tests |

## 1. Pehle test chalao (ek laptop par)
    python run_tests.py          # akhir mein ALL TESTS PASSED aana chahiye
    python failure_demo.py --mock   # 9/9 checks pass, sirf rehearsal

## 2. IPs set karo (teeno hosts ki asli IPs ipconfig se dekh kar)
Windows:
    set BOP_PROXY_HOST=192.168.43.20
    set BOP_ORIGIN_HOST=192.168.43.10
Linux:
    export BOP_PROXY_HOST=192.168.43.20
Ya seedha `config.py` mein badal do.

## 3. Client istemal
    python client.py get hospital_directory.txt
    python client.py get city_map.txt --save            # downloads/ mein save
    python client.py list
    python client.py list hospital
    python client.py pin flood_guide.txt
    python client.py check hospital_directory.txt
    python client.py stats
    python client.py shell                               # interactive

Persistent vs non-persistent (R6 comparison):
    python client.py --mode keep  get city_map.txt --repeat 10 --csv logs/keep.csv --quiet
    python client.py --mode close get city_map.txt --repeat 10 --csv logs/close.csv --quiet
Har run ka time, connect time aur bytes CSV mein jata hai (Mustafa graph ke liye use kar sakta hai).

Exit codes: 0 theek, 1 server ne error status diya (404 waghera), 2 connect/timeout/protocol error.

## 4. Asli failure demo (3 hosts par, client machine se)
    python failure_demo.py
Script khud batayegi kab origin band/shuru karna hai (Enter dabana). Poora log
`logs/failure_demo.log` mein save hota hai, report mein evidence ke taur par lagao.
Origin band hone ke baad cache expire hone ka intezar Max-Age + 1 second hai
(`--wait 5` se chhota kar sakte ho).

## 5. Wire format (Zainab/Batool ko dikhao taake sab match karein)
Request:   `COMMAND [arg]\r\n` + `Connection: KEEP|CLOSE\r\n` + `\r\n`
Response:  `BOP/1.0 <code> <NAME>\r\n` + headers (`Length`, `Category`, `Max-Age`,
           `Fetched-At`, `Source`, `Freshness`, `Connection`) + `\r\n` + body (Length bytes)
Codes: 200 LIVE, 210 CACHED, 211 STALE, 220 PINNED, 230 UNCHANGED, 231 UPDATED,
       240 OK, 250 BYE, 400 BAD_REQUEST, 404 NOT_FOUND, 503 BUSY, 504 ORIGIN_DOWN.
Agar Zainab ki spec alag format rakhe to sirf `bop_common.py` badalna padega.

## 6. Demo se pehle checklist
- Teeno hosts ping ho rahe hain, network "Private" hai, firewall mein 9090/TCP (proxy),
  8080/TCP aur 8081/UDP (origin) khule hain.
- `config.py` / environment mein asli IPs hain.
- `failure_demo.py` ke items (`DEMO_ITEM`, `DEMO_UNCACHED`) asli origin ki resources/ mein maujood hain.
- Report mein: ipconfig screenshots, network diagram, logs/failure_demo.log, CSV results.
