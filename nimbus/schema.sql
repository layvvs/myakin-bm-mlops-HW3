CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS documents (
 corpus text, document_id text, version integer, chunk_id integer, title text NOT NULL,
 body text NOT NULL, scope text NOT NULL, tenant_id text, kind text NOT NULL,
 current boolean NOT NULL, embedding vector(384) NOT NULL,
 PRIMARY KEY(corpus, document_id, version, chunk_id)
);
CREATE TABLE IF NOT EXISTS identities (uid text PRIMARY KEY, tenant text NOT NULL, role text NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (space text, tenant text, data jsonb NOT NULL, PRIMARY KEY(space,tenant));
CREATE TABLE IF NOT EXISTS statuses (space text, region text, service text, data jsonb NOT NULL, PRIMARY KEY(space,region,service));
CREATE TABLE IF NOT EXISTS tickets (space text, id text, uid text NOT NULL, tenant text NOT NULL,
 proposal text, data jsonb NOT NULL, PRIMARY KEY(space,id), UNIQUE(space,proposal));
CREATE TABLE IF NOT EXISTS dialogs (space text, id text, uid text NOT NULL, PRIMARY KEY(space,id));
CREATE TABLE IF NOT EXISTS requests (id uuid PRIMARY KEY, space text NOT NULL, uid text NOT NULL, dialog text NOT NULL,
 idem text NOT NULL, question text NOT NULL, config text NOT NULL, state text NOT NULL,
 started timestamptz NOT NULL DEFAULT now(), finished timestamptz, answer text NOT NULL DEFAULT '',
 trace jsonb NOT NULL DEFAULT '[]', proposal text, error text, UNIQUE(space,uid,idem));
CREATE UNIQUE INDEX IF NOT EXISTS one_running ON requests(space,dialog) WHERE state='running';
CREATE TABLE IF NOT EXISTS memories (space text, uid text, key text, version int NOT NULL, value text NOT NULL,
 deleted boolean NOT NULL, PRIMARY KEY(space,uid,key));
CREATE TABLE IF NOT EXISTS memory_vectors (space text,uid text,key text,version int,embedding vector(384) NOT NULL,
 PRIMARY KEY(space,uid,key));
CREATE TABLE IF NOT EXISTS proposals (space text, id text, uid text NOT NULL, dialog text NOT NULL, data jsonb NOT NULL,
 state text NOT NULL, ticket text, PRIMARY KEY(space,id));
CREATE TABLE IF NOT EXISTS confirmations (space text, uid text, idem text, proposal text NOT NULL,
 PRIMARY KEY(space,uid,idem));
CREATE TABLE IF NOT EXISTS faults (space text, kind text, remaining int NOT NULL, PRIMARY KEY(space,kind));
CREATE TABLE IF NOT EXISTS action_log (id bigserial PRIMARY KEY,space text,uid text,proposal text,ticket text, event text);
CREATE TABLE IF NOT EXISTS confirmation_traces (id uuid PRIMARY KEY,space text,uid text,proposal text,trace jsonb);
ALTER TABLE memories ADD COLUMN IF NOT EXISTS changed timestamptz NOT NULL DEFAULT now();
