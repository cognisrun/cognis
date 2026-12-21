CREATE TABLE meta (key VARCHAR PRIMARY KEY, value VARCHAR NOT NULL);
CREATE TABLE editions (
  edition_id VARCHAR PRIMARY KEY,
  setup VARCHAR NOT NULL,
  local_date DATE NOT NULL,
  phase VARCHAR NOT NULL CHECK (phase IN ('morning', 'evening')),
  edition_at TIMESTAMPTZ NOT NULL,
  zone VARCHAR NOT NULL,
  status VARCHAR NOT NULL CHECK (status = 'published'),
  contract_version INTEGER NOT NULL CHECK (contract_version = 14),
  decision VARCHAR,
  recap VARCHAR,
  reflection VARCHAR,
  UNIQUE (setup, local_date, phase)
);
CREATE TABLE stories (
  edition_id VARCHAR NOT NULL,
  rank INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 10),
  lead BOOLEAN NOT NULL,
  title VARCHAR NOT NULL,
  consequence VARCHAR NOT NULL,
  outlet VARCHAR NOT NULL,
  url VARCHAR NOT NULL,
  published_at TIMESTAMPTZ,
  topic VARCHAR,
  image_ref VARCHAR,
  alt VARCHAR,
  PRIMARY KEY (edition_id, rank),
  UNIQUE (edition_id, url)
);
