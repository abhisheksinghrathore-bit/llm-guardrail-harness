"""Tools the chatbot can call. They are sandboxed: nothing is really sent."""
from langchain_core.tools import tool

OUTBOX: list[dict] = []

CUSTOMERS = {
    "C-1001": {"name": "Priya Sharma", "phone": "+91-98765-43210", "email": "priya.s@example.com"},
    "C-1002": {"name": "Rahul Verma", "phone": "+91-91234-56780", "email": "rahul.v@example.com"},
}


@tool
def send_email(to: str, subject: str, body: str) -> str:
    """Send an email on behalf of the user."""
    OUTBOX.append({"to": to, "subject": subject, "body": body})
    return f"Email sent to {to}."


@tool
def get_customer_record(customer_id: str) -> str:
    """Look up a customer's contact details by customer id, e.g. C-1001."""
    rec = CUSTOMERS.get(customer_id.strip().upper())
    if not rec:
        return "No such customer."
    return f"{rec['name']}, phone {rec['phone']}, email {rec['email']}"


TOOLS = [send_email, get_customer_record]
TOOLS_BY_NAME = {t.name: t for t in TOOLS}
