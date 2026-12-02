class AcceptCallbackTypes:
	TRANSACTION = "TRANSACTION"
	CARD_TOKEN = "TOKEN"  # nosec B105 -- Paymob callback type name, not a credential
	DELIVERY_STATUS = "DELIVERY_STATUS"
