import 'dotenv/config';
import express from 'express';
import cors from 'cors';
import cookieParser from 'cookie-parser';
import mongoose from 'mongoose';

import authRouter from './routes/auth.js';
import servicesRouter from './routes/services.js';
import incidentsRouter from './routes/incidents.js';
import adminRouter from './routes/admin.js';
import { requireAuth } from './middleware/auth.js';

const app = express();
const PORT = process.env.PORT || 3000;
const MONGO_URI = process.env.MONGO_URI || 'mongodb://localhost:27017/nexus';

app.use(cors({ credentials: true, origin: true }));
app.use(express.json());
app.use(cookieParser());

app.use('/api/auth', authRouter);
app.use('/api/services', servicesRouter);
app.use('/api/incidents', requireAuth, incidentsRouter);
app.use('/api/admin', adminRouter);
app.use('/api/health', (req, res) => res.redirect('/api/admin/health'));

app.use((err, req, res, next) => {
  res.status(err.status || 500).json({
    success: false,
    error: err.message || 'Internal Server Error'
  });
});

await mongoose.connect(MONGO_URI, {
  maxPoolSize: 10,
  serverSelectionTimeoutMS: 5000
});
console.log(`Connected to MongoDB at ${MONGO_URI}`);

app.listen(PORT, () => {
  console.log(`Nexus API Gateway listening on port ${PORT}`);
});
