#!/usr/bin/env python3
"""
Intercept Simplifi API calls to discover investment endpoints.

This script:
1. Starts a Camoufox browser session
2. Injects network request logging
3. Navigates to Simplifi Investments page
4. Captures all API calls to services.quicken.com
5. Outputs the endpoints we can use
"""
import json
import time
import requests
from pathlib import Path

CAMOFOX_URL = "http://localhost:9377"
SIMPLIFI_BASE = "https://services.quicken.com"

# Load token
token_path = Path.home() / ".simplifi_token"
if not token_path.exists():
    print("No token found. Run test_simplifi.py first.")
    exit(1)

token = token_path.read_text().strip()
print(f"Token loaded: {token[:20]}...")

# Step 1: Create a browser tab
print("\n=== Creating browser tab ===")
resp = requests.post(f"{CAMOFOX_URL}/tabs", json={
    "userId": "simplifi_investigator",
    "sessionKey": "investigate",
    "url": "about:blank"
})
tab_id = resp.json()["tabId"]
print(f"Tab created: {tab_id}")

# Step 2: Inject network interceptor via JavaScript
print("\n=== Injecting network interceptor ===")
interceptor_js = """
(() => {
    window.__captured_requests = [];
    
    // Intercept fetch
    const originalFetch = window.fetch;
    window.fetch = async function(...args) {
        const [url, options] = args;
        const entry = {
            type: 'fetch',
            url: typeof url === 'string' ? url : url.url,
            method: options?.method || 'GET',
            headers: options?.headers || {},
            body: options?.body || null,
            timestamp: Date.now()
        };
        
        try {
            const response = await originalFetch.apply(this, args);
            const clone = response.clone();
            try {
                const text = await clone.text();
                entry.status = response.status;
                entry.response_preview = text.substring(0, 500);
                entry.response_size = text.length;
            } catch(e) {}
            
            window.__captured_requests.push(entry);
            return response;
        } catch(e) {
            entry.error = e.message;
            window.__captured_requests.push(entry);
            throw e;
        }
    };
    
    // Intercept XMLHttpRequest
    const originalXHROpen = XMLHttpRequest.prototype.open;
    const originalXHRSend = XMLHttpRequest.prototype.send;
    
    XMLHttpRequest.prototype.open = function(method, url, ...args) {
        this.__captured_info = { method, url, type: 'xhr' };
        return originalXHROpen.apply(this, [method, url, ...args]);
    };
    
    XMLHttpRequest.prototype.send = function(body) {
        if (this.__captured_info) {
            this.__captured_info.body = body;
            this.__captured_info.timestamp = Date.now();
            
            this.addEventListener('load', function() {
                this.__captured_info.status = this.status;
                this.__captured_info.response_preview = this.responseText?.substring(0, 500);
                this.__captured_info.response_size = this.responseText?.length;
                window.__captured_requests.push(this.__captured_info);
            });
        }
        return originalXHRSend.apply(this, [body]);
    };
    
    console.log('Network interceptor installed');
})();
"""

resp = requests.post(f"{CAMOFOX_URL}/tabs/{tab_id}/evaluate", json={
    "userId": "simplifi_investigator",
    "expression": interceptor_js
})
print(f"Interceptor installed: {resp.json()}")

# Step 3: Set auth cookies and navigate to Simplifi
print("\n=== Setting auth cookies ===")
# The token needs to be set as a cookie or in localStorage
# Let's navigate to Simplifi first and inject the token

resp = requests.post(f"{CAMOFOX_URL}/tabs/{tab_id}/navigate", json={
    "userId": "simplifi_investigator",
    "url": "https://simplifi.quicken.com"
})
print(f"Navigated to Simplifi: {resp.json()}")

time.sleep(3)

# Step 4: Inject the token into localStorage
print("\n=== Injecting auth token ===")
inject_js = f"""
(() => {{
    // Store the token
    localStorage.setItem('simplifi_api_token', '{token}');
    console.log('Token injected');
}})();
"""
resp = requests.post(f"{CAMOFOX_URL}/tabs/{tab_id}/evaluate", json={
    "userId": "simplifi_investigator",
    "expression": inject_js
})
print(f"Token injected: {resp.json()}")

# Step 5: Navigate to Investments page
print("\n=== Navigating to Investments page ===")
resp = requests.post(f"{CAMOFOX_URL}/tabs/{tab_id}/navigate", json={
    "userId": "simplifi_investigator",
    "url": "https://simplifi.quicken.com/investments"
})
print(f"Navigated: {resp.json()}")

# Wait for page to load and API calls to complete
print("Waiting for page to load...")
time.sleep(5)

# Step 6: Capture all requests
print("\n=== Capturing API calls ===")
resp = requests.post(f"{CAMOFOX_URL}/tabs/{tab_id}/evaluate", json={
    "userId": "simplifi_investigator",
    "expression": "JSON.stringify(window.__captured_requests || [])"
})

try:
    captured = json.loads(resp.json().get("result", "[]"))
except:
    captured = []

# Filter for Quicken API calls
quicken_calls = [
    req for req in captured 
    if "quicken.com" in req.get("url", "") or "simplifi" in req.get("url", "")
]

print(f"\nTotal captured requests: {len(captured)}")
print(f"Quicken/Simplifi API calls: {len(quicken_calls)}")

# Output the endpoints
print("\n" + "="*60)
print("DISCOVERED ENDPOINTS")
print("="*60)

endpoints = {}
for req in quicken_calls:
    url = req.get("url", "")
    method = req.get("method", "GET")
    key = f"{method} {url.split('?')[0]}"
    
    if key not in endpoints:
        endpoints[key] = {
            "method": method,
            "url": url.split('?')[0],
            "full_url": url,
            "headers": req.get("headers", {}),
            "body": req.get("body"),
            "status": req.get("status"),
            "response_size": req.get("response_size"),
            "response_preview": req.get("response_preview", "")[:200]
        }

for key, ep in sorted(endpoints.items()):
    print(f"\n{ep['method']} {ep['url']}")
    print(f"  Status: {ep['status']}")
    print(f"  Response size: {ep['response_size']} bytes")
    if ep['body']:
        print(f"  Body: {ep['body'][:200]}")
    if ep['response_preview']:
        try:
            preview = json.loads(ep['response_preview'])
            print(f"  Response keys: {list(preview.keys()) if isinstance(preview, dict) else 'array'}")
        except:
            print(f"  Response preview: {ep['response_preview'][:100]}")

# Save full results
output_path = Path.home() / "simplifi_endpoints.json"
with open(output_path, "w") as f:
    json.dump({
        "quicken_calls": quicken_calls,
        "endpoints": endpoints
    }, f, indent=2)

print(f"\nFull results saved to {output_path}")

# Cleanup
print("\n=== Cleaning up ===")
requests.delete(f"{CAMOFOX_URL}/sessions/simplifi_investigator")
print("Done!")
