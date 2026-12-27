CREATE TABLE customers (
	id SERIAL NOT NULL, 
	name VARCHAR NOT NULL, 
	email VARCHAR NOT NULL, 
	type VARCHAR NOT NULL, 
	line1 VARCHAR NOT NULL, 
	city VARCHAR NOT NULL, 
	postal_code VARCHAR NOT NULL, 
	country VARCHAR NOT NULL, 
	state VARCHAR NOT NULL, 
	tax_id VARCHAR NOT NULL, 
	tax_id_verified BOOLEAN NOT NULL, 
	exemption_ref VARCHAR NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (email)
);

CREATE TABLE webhook_events (
	id VARCHAR NOT NULL, 
	type VARCHAR NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE invoices (
	id SERIAL NOT NULL, 
	customer_id INTEGER NOT NULL, 
	status VARCHAR NOT NULL, 
	reason VARCHAR NOT NULL, 
	plan VARCHAR NOT NULL, 
	interval VARCHAR NOT NULL, 
	currency VARCHAR NOT NULL, 
	net INTEGER NOT NULL, 
	tax INTEGER NOT NULL, 
	total INTEGER NOT NULL, 
	detail JSON NOT NULL, 
	idempotency_key VARCHAR, 
	stripe_session_id VARCHAR, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	paid_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(customer_id) REFERENCES customers (id), 
	UNIQUE (idempotency_key)
);

CREATE INDEX ix_invoices_customer_id ON invoices (customer_id);

CREATE TABLE subscriptions (
	id SERIAL NOT NULL, 
	customer_id INTEGER NOT NULL, 
	plan VARCHAR NOT NULL, 
	interval VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	anchor TIMESTAMP WITHOUT TIME ZONE, 
	period_start TIMESTAMP WITHOUT TIME ZONE, 
	period_end TIMESTAMP WITHOUT TIME ZONE, 
	cancel_at_period_end BOOLEAN NOT NULL, 
	pending_plan VARCHAR, 
	pending_interval VARCHAR, 
	PRIMARY KEY (id), 
	UNIQUE (customer_id), 
	FOREIGN KEY(customer_id) REFERENCES customers (id)
);

CREATE TABLE payments (
	id SERIAL NOT NULL, 
	invoice_id INTEGER NOT NULL, 
	provider_ref VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	amount INTEGER NOT NULL, 
	reason VARCHAR NOT NULL, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(invoice_id) REFERENCES invoices (id), 
	UNIQUE (provider_ref)
);

CREATE INDEX ix_payments_invoice_id ON payments (invoice_id);
