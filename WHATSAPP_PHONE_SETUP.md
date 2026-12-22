# WhatsApp Business on a second phone

There are two different situations. Use the correct one for the production number.

## A. The number is already active in the WhatsApp Business mobile app

Use a **companion phone / linked device** rather than registering the number again.

On the second phone:

1. Install WhatsApp Business.
2. Choose **Link as companion device** so the phone displays a QR code.

On the primary WhatsApp Business phone:

1. Open **Linked devices**.
2. Choose **Link a device**.
3. Scan the QR code shown on the second phone.

This keeps the same account available on both devices without moving the account to the second phone.

## B. The number currently exists only in WhatsApp Cloud API

Do **not** type the number into WhatsApp Business and verify it as a new registration yet.

First enable the supported WhatsApp Business App + Cloud API **Coexistence** path for the number/account. After the mobile Business app is established as the primary app account, additional phones can then be linked as companion devices.

Because Meta onboarding options depend on the current WABA/number state, verify this step in Meta Business Manager before changing the production registration.

## Important

- Do not delete the Meta phone number or WABA to add the second phone.
- Do not change `WHATSAPP_PHONE_NUMBER_ID` in the server unless the Meta phone-number resource actually changes.
- After any Meta onboarding change, send one test customer message and confirm that the webhook still receives `messages` events and the application still replies.
