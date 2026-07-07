import logging
import requests
import uuid
from urllib.parse import urljoin

logger = logging.getLogger("simplifiapi")

SIMPLIFI_ENDPOINT = "https://services.quicken.com"


class Client():

    def __init__(self):
        self.session = requests.Session()

    def get_token(self, email, password):
        # Step 1: Oauth authorize
        body = {
            "clientId": "acme_web",
            "mfaChannel": None,
            "mfaCode": None,
            "password": password,
            "redirectUri": "https://app.simplifimoney.com/login",
            "responseType": "code",
            "threatMetrixRequestId": None,
            "threatMetrixSessionId": str(uuid.uuid4()),
            "username": email,
        }
        r = self.session.post(
            url="https://services.quicken.com/oauth/authorize", json=body)
        data = r.json()
        status = data.get("status")
        if (status == "MFA code sent"):
            mfaChannel = data.get("mfaChannel")
            logger.warning("MFA Channel: {}".format(mfaChannel))
            mfaCode = input("MFA Code: ")
            body["mfaChannel"] = mfaChannel
            body["mfaCode"] = mfaCode
            r = requests.post(
                url="https://services.quicken.com/oauth/authorize", json=body)
            r.raise_for_status()
            data = r.json()
            status = data.get("status")
            if (status != "User passed MFA"):
                logger.error("Login failed.")
                logger.error(r.json())
                return
        code = r.json().get("code")

        # Step 2: Get token
        r = self.session.post(url="https://services.quicken.com/oauth/token",
                              json={
                                  "clientId": "acme_web",
                                  "clientSecret": "BCDCxXwdWYcj@bK6",
                                  "grantType": "authorization_code",
                                  "code": code,
                                  "redirectUri": "https://app.simplifimoney.com/login"
                              })
        r.raise_for_status()
        token = r.json().get("accessToken")

        logger.warn("Retrieved token {}".format(token))

        return token

    def verify_token(self, token) -> bool:
        headers = {"Authorization": "Bearer {}".format(token)}

        r = self.session.get(url="https://services.quicken.com/userprofiles/me",
                             headers=headers)
        if (r.status_code != 200):
            logger.error("Error code: {}".format(r.status_code))
            logger.error(r.json())
            return False
        data = r.json()
        userId = data.get("id")
        logger.warn("User {} logged in.".format(userId))

        # Update session
        self.session.headers.update(headers)

        return True

    def _unpaginate(self, path: str, **kargs):
        nextLink = path
        data = []
        while nextLink:
            logger.warn("Fetching {}".format(nextLink))
            r = self.session.get(url=urljoin(
                SIMPLIFI_ENDPOINT, nextLink), **kargs)
            r.raise_for_status()
            data.extend(r.json()["resources"])
            nextLink = r.json().get("metaData").get("nextLink")
        return data

    def get_datasets(self, limit: int = 1000):
        return self._unpaginate(path="/datasets",
                                params={
                                    limit: limit,
                                })

    def get_accounts(self, datasetId: str):
        return self._unpaginate(path="/accounts",
                                headers={
                                     "Qcs-Dataset-Id": datasetId,
                                },
                                params={
                                    "limit": 1000,
                                })

    def get_transactions(self, datasetId: str):
        return self._unpaginate(path="/transactions",
                                headers={
                                     "Qcs-Dataset-Id": datasetId,
                                },
                                params={
                                    "limit": 1000,
                                })

    def get_tags(self, datasetId: str):
        return self._unpaginate(path="/tags",
                                headers={
                                     "Qcs-Dataset-Id": datasetId,
                                },
                                params={
                                    "limit": 1000,
                                })

    def get_categories(self, datasetId: str):
        return self._unpaginate(path="/categories",
                                headers={
                                     "Qcs-Dataset-Id": datasetId,
                                },
                                params={
                                    "limit": 1000,
                                })

    def get_account_details(self, accountId: str, datasetId: str = "") -> dict:
        """Get detailed account information including balance."""
        headers = dict(self.session.headers)
        if datasetId:
            headers["Qcs-Dataset-Id"] = datasetId
        r = self.session.get(
            url=urljoin(SIMPLIFI_ENDPOINT, f"/accounts/{accountId}"),
            headers=headers
        )
        r.raise_for_status()
        return r.json()

    def get_investment_accounts(self, datasetId: str) -> list:
        """Get all investment accounts with their balances."""
        accounts = self.get_accounts(datasetId)
        investment_accounts = []
        
        for acc in accounts:
            if acc.get("type") == "INVESTMENT":
                # Get full details for balance
                details = self.get_account_details(acc["id"], datasetId)
                investment_accounts.append({
                    "id": details.get("id"),
                    "name": details.get("name"),
                    "type": details.get("type"),
                    "subtype": details.get("subType"),
                    "balance": details.get("onlineBalance", 0) or 0,
                    "currency": details.get("currency", "USD"),
                    "last_synced": details.get("lastSuccessfulRefreshAt"),
                })
        
        return investment_accounts

    def get_holdings(self, datasetId: str, accountId: str = "") -> list:
        """Get investment holdings.
        
        Note: This endpoint may return empty results if holdings data
        is not available through the API.
        """
        headers = dict(self.session.headers)
        headers["Qcs-Dataset-Id"] = datasetId
        
        params = {"limit": 1000}
        if accountId:
            params["accountId"] = accountId
        
        try:
            r = self.session.get(
                url=urljoin(SIMPLIFI_ENDPOINT, "/investments/holdings"),
                headers=headers,
                params=params
            )
            r.raise_for_status()
            return r.json().get("resources", [])
        except Exception as e:
            logger.warning(f"Failed to fetch holdings: {e}")
            return []

    def get_net_worth(self, datasetId: str) -> dict:
        """Calculate net worth from all accounts."""
        accounts = self.get_accounts(datasetId)
        
        total_assets = 0
        total_liabilities = 0
        account_summary = []
        
        asset_types = {"INVESTMENT", "BANK", "REAL_ESTATE", "VEHICLE"}
        liability_types = {"LOAN", "CREDIT"}
        
        for acc in accounts:
            details = self.get_account_details(acc["id"], datasetId)
            balance = details.get("onlineBalance", 0) or 0
            acc_type = details.get("type", "")
            name = details.get("name", "")
            
            account_summary.append({
                "name": name,
                "type": acc_type,
                "balance": balance,
            })
            
            if acc_type in asset_types:
                total_assets += balance
            elif acc_type in liability_types:
                total_liabilities += abs(balance)
        
        return {
            "total_assets": total_assets,
            "total_liabilities": total_liabilities,
            "net_worth": total_assets - total_liabilities,
            "accounts": account_summary,
        }
