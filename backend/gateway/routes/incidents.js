import express from 'express';
import { Incident } from '../models.js';

const router = express.Router();

router.get('/', async (req, res) => {
  const { status, severity, service, limit = 50 } = req.query;
  const query = {};

  if (status) query.status = status;
  if (severity) query.severity = severity;
  if (service) query.service = service;

  const incidents = await Incident.find(query)
    .sort({ detectedAt: -1 })
    .limit(Number(limit));

  res.json({ success: true, count: incidents.length, data: incidents });
});

router.post('/', async (req, res) => {
  const { id, service, severity, symptoms, initialTimelineDetail } = req.body;
  if (!id || !service) {
    return res.status(400).json({ success: false, error: 'id and service are required' });
  }

  const incident = await Incident.create({
    _id: id,
    service,
    severity: severity || 'MEDIUM',
    symptoms: symptoms || [],
    timeline: [
      {
        timestamp: new Date(),
        event: 'INCIDENT_CREATED',
        detail: initialTimelineDetail || `Incident detected on ${service}`
      }
    ]
  });

  res.status(201).json({ success: true, data: incident });
});

router.get('/:id', async (req, res) => {
  const incident = await Incident.findById(req.params.id);
  if (!incident) {
    return res.status(404).json({ success: false, error: 'Incident not found' });
  }
  res.json({ success: true, data: incident });
});

router.patch('/:id/status', async (req, res) => {
  const { status, detail } = req.body;
  const update = { status };

  if (status === 'RESOLVED') {
    update.resolvedAt = new Date();
  }

  const incident = await Incident.findByIdAndUpdate(
    req.params.id,
    {
      $set: update,
      $push: {
        timeline: {
          timestamp: new Date(),
          event: `STATUS_${status}`,
          detail: detail || `Status transitioned to ${status}`
        }
      }
    },
    { new: true, runValidators: true }
  );

  if (!incident) {
    return res.status(404).json({ success: false, error: 'Incident not found' });
  }

  res.json({ success: true, data: incident });
});

router.post('/:id/timeline', async (req, res) => {
  const { event, detail } = req.body;
  if (!event) {
    return res.status(400).json({ success: false, error: 'event is required' });
  }

  const incident = await Incident.findByIdAndUpdate(
    req.params.id,
    {
      $push: {
        timeline: {
          timestamp: new Date(),
          event,
          detail: detail || ''
        }
      }
    },
    { new: true }
  );

  if (!incident) {
    return res.status(404).json({ success: false, error: 'Incident not found' });
  }

  res.json({ success: true, data: incident });
});

router.post('/:id/evidence', async (req, res) => {
  const { bucket, evidence } = req.body;
  const allowedBuckets = ['metric', 'log', 'dependency', 'historical'];

  if (!allowedBuckets.includes(bucket)) {
    return res.status(400).json({
      success: false,
      error: `bucket must be one of: ${allowedBuckets.join(', ')}`
    });
  }

  const field = `evidence.${bucket}`;
  const incident = await Incident.findByIdAndUpdate(
    req.params.id,
    {
      $push: { [field]: evidence },
      $set: { status: 'INVESTIGATING' }
    },
    { new: true }
  );

  if (!incident) {
    return res.status(404).json({ success: false, error: 'Incident not found' });
  }

  res.json({ success: true, data: incident });
});

router.post('/:id/diagnosis', async (req, res) => {
  const { rootCause, confidence, candidates, method, explanation } = req.body;

  const incident = await Incident.findByIdAndUpdate(
    req.params.id,
    {
      $set: {
        status: 'DIAGNOSED',
        diagnosis: {
          rootCause,
          confidence,
          candidates,
          method,
          explanation
        }
      },
      $push: {
        timeline: {
          timestamp: new Date(),
          event: 'DIAGNOSIS_COMPLETED',
          detail: `Root cause identified as ${rootCause} with ${Math.round((confidence || 0) * 100)}% confidence`
        }
      }
    },
    { new: true }
  );

  if (!incident) {
    return res.status(404).json({ success: false, error: 'Incident not found' });
  }

  res.json({ success: true, data: incident });
});

export default router;
