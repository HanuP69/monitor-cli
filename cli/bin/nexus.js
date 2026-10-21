#!/usr/bin/env node

import { Command } from 'commander';
import { handleRegister, handleLogin, handleLogout, handleWhoami } from '../src/commands/auth.js';
import { handleStatus } from '../src/commands/status.js';
import { handleListIncidents, handleTriageIncident } from '../src/commands/incidents.js';
import { handleStress } from '../src/commands/stress.js';
import { handleEvaluate } from '../src/commands/benchmark.js';
import { handleReplay } from '../src/commands/replay.js';
import { handleMonitor } from '../src/commands/monitor.js';

const program = new Command();

program
  .name('nexus')
  .description('Autonomous Incident Intelligence and SRE Triage CLI')
  .version('1.0.0');

const auth = program.command('auth').description('Manage operator session and authentication');

auth
  .command('register <email> <password> <name>')
  .description('Register a new operator account and create session')
  .option('-r, --role <role>', 'Operator role: ADMIN, OPERATOR, VIEWER', 'OPERATOR')
  .action(handleRegister);

auth
  .command('login <email> <password>')
  .description('Authenticate with email and password and store session locally')
  .action(handleLogin);

auth
  .command('logout')
  .description('Terminate active session and purge local token')
  .action(handleLogout);

auth
  .command('whoami')
  .description('Display details of current active session')
  .action(handleWhoami);

program
  .command('status')
  .description('Probe cluster health, database state, and microservice topology')
  .action(handleStatus);

program
  .command('incidents')
  .description('List all active and resolved incidents from the ledger')
  .action(handleListIncidents);

program
  .command('triage <incidentId>')
  .description('Inspect forensic dossier, evidence matrix, and Bayesian root-cause analysis')
  .action(handleTriageIncident);

program
  .command('stress')
  .description('Generate concurrent physical HTTP load to test saturation and bottlenecks')
  .option('-u, --url <endpoint>', 'Target HTTP endpoint', 'http://localhost:3001/orders')
  .option('-c, --concurrency <count>', 'Number of concurrent workers', '50')
  .option('-r, --requests <count>', 'Total number of requests to dispatch', '300')
  .option('-m, --method <method>', 'HTTP method', 'POST')
  .option('-d, --data <json>', 'HTTP request body JSON string')
  .action(handleStress);

program
  .command('evaluate')
  .description('Run evaluation benchmark on real-world production incident traces or synthetic scenarios')
  .option('-r, --real', 'Evaluate on 50 real-world production incident traces')
  .option('--real-noisy', 'Evaluate on real multi-modal traces with continuous telemetry noise from WWW 2025 RCAEval')
  .option('--rcaeval', 'Evaluate on 100 RCAEval benchmark failure traces (Online Boutique / TrainTicket)')
  .option('--gaia', 'Evaluate on 100 GAIA benchmark failure traces (CloudWise MicroSS)')
  .option('-d, --dataset <path>', 'Custom path to labeled JSON dataset file')
  .option('-c, --count <count>', 'Number of iterations if running synthetic mode', '50')
  .action(handleEvaluate);

program
  .command('replay <filePath>')
  .description('Ingest and diagnose an external real-world production telemetry JSON dataset')
  .action(handleReplay);

program
  .command('monitor')
  .description('Architecture-agnostic infrastructure & microservice sniffer with autonomous Bayesian triage')
  .option('-c, --config <path>', 'Path to cluster manifest JSON file')
  .option('-t, --ticks <count>', 'Number of stream ticks to observe')
  .option('-i, --interval <ms>', 'Polling interval in milliseconds', '1500')
  .action(handleMonitor);

program.parse(process.argv);
