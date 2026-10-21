import mongoose from 'mongoose';
import crypto from 'crypto';

const userSchema = new mongoose.Schema(
  {
    email: { type: String, required: true, unique: true, lowercase: true, trim: true },
    passwordHash: { type: String, required: true },
    salt: { type: String, required: true },
    name: { type: String, required: true },
    role: {
      type: String,
      enum: ['ADMIN', 'OPERATOR', 'VIEWER'],
      default: 'OPERATOR'
    }
  },
  { timestamps: true }
);

userSchema.statics.hashPassword = function (password) {
  const salt = crypto.randomBytes(16).toString('hex');
  const hash = crypto.scryptSync(password, salt, 64).toString('hex');
  return { salt, hash };
};

userSchema.methods.verifyPassword = function (password) {
  const hash = crypto.scryptSync(password, this.salt, 64).toString('hex');
  return this.passwordHash === hash;
};

const serviceSchema = new mongoose.Schema(
  {
    _id: { type: String, required: true },
    name: { type: String, required: true },
    status: {
      type: String,
      enum: ['HEALTHY', 'DEGRADED', 'UNHEALTHY', 'DOWN'],
      default: 'HEALTHY'
    },
    dependencies: { type: [String], default: [] },
    lastHealthCheck: { type: Date, default: Date.now }
  },
  { timestamps: true, _id: false }
);

const incidentSchema = new mongoose.Schema(
  {
    _id: { type: String, required: true },
    status: {
      type: String,
      enum: ['DETECTED', 'INVESTIGATING', 'DIAGNOSED', 'RECOVERING', 'RESOLVED', 'ESCALATED'],
      default: 'DETECTED'
    },
    severity: {
      type: String,
      enum: ['LOW', 'MEDIUM', 'HIGH', 'CRITICAL'],
      default: 'MEDIUM'
    },
    service: { type: String, required: true, ref: 'Service' },
    detectedAt: { type: Date, default: Date.now },
    resolvedAt: { type: Date },
    symptoms: [
      {
        metric: { type: String },
        value: { type: Number },
        baseline: { type: Number },
        zScore: { type: Number }
      }
    ],
    timeline: [
      {
        timestamp: { type: Date, default: Date.now },
        event: { type: String, required: true },
        detail: { type: String }
      }
    ],
    evidence: {
      metric: { type: [mongoose.Schema.Types.Mixed], default: [] },
      log: { type: [mongoose.Schema.Types.Mixed], default: [] },
      dependency: { type: [mongoose.Schema.Types.Mixed], default: [] },
      historical: { type: [mongoose.Schema.Types.Mixed], default: [] }
    },
    diagnosis: {
      rootCause: { type: String },
      confidence: { type: Number },
      candidates: { type: mongoose.Schema.Types.Mixed },
      method: { type: String },
      explanation: { type: String }
    },
    recovery: {
      action: { type: String },
      status: {
        type: String,
        enum: ['PENDING', 'EXECUTING', 'SUCCESS', 'FAILED']
      },
      approvalMode: {
        type: String,
        enum: ['AUTOMATIC', 'MANUAL']
      },
      executedAt: { type: Date }
    },
    evaluation: {
      groundTruth: { type: String },
      correct: { type: Boolean },
      detectionMs: { type: Number },
      diagnosisMs: { type: Number },
      recoveryMs: { type: Number }
    }
  },
  { timestamps: true, _id: false }
);

const eventSchema = new mongoose.Schema(
  {
    eventId: { type: String, required: true, unique: true },
    timestamp: { type: Date, default: Date.now },
    source: { type: String, required: true },
    type: { type: String, required: true },
    topic: { type: String, required: true },
    payload: { type: mongoose.Schema.Types.Mixed, default: {} },
    createdAt: { type: Date, default: Date.now, expires: 86400 }
  }
);

const agentRunSchema = new mongoose.Schema(
  {
    incidentId: { type: String, required: true, ref: 'Incident' },
    agent: { type: String, required: true },
    status: {
      type: String,
      enum: ['STARTED', 'COMPLETED', 'FAILED'],
      default: 'STARTED'
    },
    startedAt: { type: Date, default: Date.now },
    completedAt: { type: Date },
    evidence: { type: mongoose.Schema.Types.Mixed, default: {} },
    durationMs: { type: Number }
  },
  { timestamps: true }
);

export const User = mongoose.model('User', userSchema);
export const Service = mongoose.model('Service', serviceSchema);
export const Incident = mongoose.model('Incident', incidentSchema);
export const Event = mongoose.model('Event', eventSchema);
export const AgentRun = mongoose.model('AgentRun', agentRunSchema);
