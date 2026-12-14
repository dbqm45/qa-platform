# Example Shop: pages and API

The Example Shop of `examples/app/shop_app.py`. UI and API on one address.

## Pages

| Address | What is on it |
|---|---|
| `/login` | heading "Sign in"; field "Username"; field "Password"; button "Log in" (`testid:login-button`); an error shows in `testid:login-error` |
| `/dashboard` | heading "Dashboard"; greeting `testid:greeting` ("Welcome, <name>"); section `testid:orders` with heading "Your orders", each order as "<product> (quantity <n>)", or "No orders yet"; button "Log out" |
| `/contact` | heading "Contact us"; field "Name"; field "Email"; select "Topic" with "Order question", "Delivery", "Something else"; field "Message"; checkbox "I agree to be contacted"; button "Send"; errors as a list in `testid:contact-errors`; success heading `testid:contact-success` ("Thank you, <name>!") |

Every page has a menu with the links "Sign in" and "Contact".

## API (JSON)

| Request | Answer |
|---|---|
| `GET /api/health` | 200 `{"status": "ok"}` |
| `POST /api/login` `{"username", "password"}` | 200 `{"token", "name"}`; 401 or 403 `{"error"}` |
| `GET /api/orders` with `Authorization: Bearer <token>` | 200 `{"orders": [...]}`; 401 `{"error"}` |
| `POST /api/orders` `{"product", "quantity"}` with the token | 201 the order `{"id", "user", "product", "quantity", "total"}`; 422 `{"errors": [...]}`; 401 `{"error"}` |

Test users: `alice` / `correct-password` (Alice), `bob` / `bob-password` (Bob), `carol` / `carol-password` (Carol).
