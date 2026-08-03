-- Runs once, on first initialization of the postgres volume.
-- agent_kernel is created by POSTGRES_DB; this adds the test database so the
-- suite never touches development data.
CREATE DATABASE agent_kernel_test OWNER kernel;
