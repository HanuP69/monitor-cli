import express from 'express';
import { Service } from '../models.js';

const router = express.Router();

router.get('/', async (req, res) => {
  const services = await Service.find().sort({ name: 1 });
  res.json({ success: true, data: services });
});

router.post('/', async (req, res) => {
  const { id, name, dependencies, status } = req.body;
  if (!id || !name) {
    return res.status(400).json({ success: false, error: 'id and name are required' });
  }

  const service = await Service.findByIdAndUpdate(
    id,
    {
      _id: id,
      name,
      dependencies: dependencies || [],
      status: status || 'HEALTHY',
      lastHealthCheck: new Date()
    },
    { new: true, upsert: true, runValidators: true }
  );

  res.status(201).json({ success: true, data: service });
});

router.get('/:id', async (req, res) => {
  const service = await Service.findById(req.params.id);
  if (!service) {
    return res.status(404).json({ success: false, error: 'Service not found' });
  }
  res.json({ success: true, data: service });
});

router.patch('/:id/status', async (req, res) => {
  const { status } = req.body;
  const service = await Service.findByIdAndUpdate(
    req.params.id,
    { status, lastHealthCheck: new Date() },
    { new: true, runValidators: true }
  );
  if (!service) {
    return res.status(404).json({ success: false, error: 'Service not found' });
  }
  res.json({ success: true, data: service });
});

export default router;
